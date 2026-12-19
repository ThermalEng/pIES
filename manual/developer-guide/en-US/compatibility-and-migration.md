# Public Contract Compatibility and Data Migration Policy

> Status: Effective Specification; Spec Version: `1.0.0`; Governing Spec: [Architecture Constitution](ARCHITECTURE_CONSTITUTION.md) (`1.30.0`)

This page is the **sole authoritative** specification governing product versioning, public contract freeze boundaries, data upgrade/migration guarantees, and third-party artifact compatibility starting with the `2.0.0` general public release.

## 1. Product Semantic Versioning (`MAJOR.MINOR.PATCH`)

| Segment | Trigger | Compatibility Guarantee |
|---|---|---|
| `MAJOR` (e.g. `2.0.0 → 3.0.0`) | ADR-approved breaking public contract change, core architectural overhaul, or retirement of required migration prerequisites | Breaking changes allowed; MUST ship with an explicit upgrade window, retired baseline list, and migration guide |
| `MINOR` (e.g. `2.0.0 → 2.1.0`) | Backward-compatible features, optional fields, new public units, or new built-in device/plugin capabilities | Preserves compatibility for public files, HTTP APIs, editable drafts, frozen evidence, and third-party artifacts within the same major line |
| `PATCH` (e.g. `2.0.0 → 2.0.1`) | Bug fixes, performance improvements, copy corrections, and security hardening | Introduces no new required public fields or breaking behavior changes |

The product version is anchored to package metadata (`backend/pyproject.toml` as the primary product version source, kept synchronized across all workspace subpackages) and remains strictly distinct from file contract `schema_version`, third-party solver software versions (e.g. HiGHS `1.16.1`), and device prototype revisions (e.g. `r3`).

## 2. Frozen Public Contract Baseline (`schema_version: "1.0.0"`)

`2.0.0` formally freezes all **14 public JSON Schemas** under `contracts/schemas/` at the `"1.0.0"` stable baseline:

- Devices & Data: `ies.device-model`, `ies.device-data`, `ies.price-series`, `ies.data-generator-input`
- Computation & Evaluation: `ies.calculation-config`, `ies.solver-bundle`, `ies.variable-map-header`, `ies.primal-solution`, `ies.engineering-solution`, `ies.financial-evaluation`, `ies.evaluation-report`
- Platform & Ecosystem: `ies.algorithm-plugin`, `ies.market-index`, `ies.market-submission`, `ies.publishers`, `ies.platform-semantics` (alongside `ies.project-package` and `ies.ops-backup`)

### Evolution Rules Within a Major Line (`2.x`)

- **Permitted**: Adding backward-compatible optional fields, carrying extensions under namespaced `extensions` keys, expanding the public unit vocabulary, or adding read-only response fields / new endpoints.
- **Prohibited**: Removing or renaming frozen required fields, tightening previously valid value domains, altering existing physical unit dimensions or financial bases, or masking invalid input via silent legacy aliases, response unions, or fallback parsing.
- **When `schema_version` Bumps**: Only an ADR-approved breaking contract overhaul bumps the affected `schema_version` to `"2.0.0"` alongside a product MAJOR release. Unknown or incompatible inputs always fail explicitly against the current schema and domain rules.

## 3. Data Compatibility Tiers and Lifecycle Boundaries

| Data Artifact | Minor Upgrade (`2.x → 2.y`) | Pilot Upgrade (`1.x → 2.0.0`) | Downgrade & Traceability Semantics |
|---|---|---|---|
| **PostgreSQL Database Schema** | Automatic forward-only idempotent versioned migrations | All `1.2.0`–`1.10.0` migrations retained for smooth backup-first direct upgrade | **No automatic down-migrations**; older code against a newer DB is hard-blocked by `FutureMigrationError` |
| **Editable Project Drafts, Configs & Datasets** | Remain loadable and editable across minor releases | Preserved after startup migrations | Snapshot atomically via `pies-ops backup` before upgrades; roll back via `pies-ops rollback` / `restore` |
| **Offline Project Packages (`*.zip`)** | Packages exported within the same major line import with deterministic validation and `dataset_id` remapping | Packages conforming to `1.0.0` public contracts import directly | Missing required fields or contract violations fail explicitly at import boundaries without silently dropping data |
| **Immutable Historical Snapshots & Evidence (`CalcSnapshot` / `Evidence` / Exports)** | Retained read-only forever; readable and exportable across minor versions | Preserved verbatim for traceability | **Never rewritten from current drafts**; re-solving with newer solvers or plugins is not promised to reproduce bit-identical floating-point values |

### Forward Migration Retirement Window

- Database schema evolution proceeds strictly forward via `backend/iesplan/migrations/` and is observable read-only under the `migrations` block of `GET /api/admin/health`.
- When a future major release retires obsolete transition scripts, retired IDs are recorded in `RETIRED_MIGRATION_VERSIONS` and required baseline checkpoints in `REQUIRED_PREREQUISITE_VERSIONS`:
  - Fresh empty databases create tables from current models and stamp active migrations directly;
  - Existing databases missing required prerequisites fail fast with `UnsupportedUpgradePathError`, directing operators to step through the documented bridge release first.

## 4. Upgrade and Rollback Operational Boundaries

Single-host Docker upgrades, backups, and rollbacks run uniformly through `scripts/pies-ops.sh` (Linux/macOS) or `scripts/pies-ops.ps1` (Windows) (see [Deployment and Operations](deployment.md) for full CLI usage):

1. **Mandatory Pre-Upgrade Backup**: `pies-ops upgrade` pauses writes, creates a consistent `ies.ops-backup@1.0.0` archive (covering PostgreSQL custom dump, `/data/objects`, `.env` / deploy config, and outer `.sha256`), and tags rollback images for both application services and ready plugins.
2. **Rollback Integrity**: Operators MUST NOT roll back application code/images alone against an already migrated database; always run `pies-ops rollback` (or `restore`) to restore the matched database, object store, and plugin images together.
3. **Incremental Official Suite Convergence**: On startup after upgrade, built-in suite convergence installs newly introduced official artifacts and refreshes changed active built-in artifacts based on declared `(version/revision, compatibility.pies)` metadata while enforcing three invariants:
   - **Never resurrects** official artifacts explicitly disabled by an administrator;
   - **Never overwrites** non-built-in replacements installed via local upload or online market;
   - **Preserves per-user** device and plugin enablement preferences.

## 5. Third-Party Device Prototype and Algorithm Plugin Compatibility

- **Declaring `compatibility.pies`**: Device prototypes (`meta.yaml`) and algorithm plugins (`meta.yaml` / `plugin.yaml`) MUST declare an explicit SemVer range (recommended `>=2.0.0,<3.0.0`; artifacts proven compatible with earlier `1.x` contracts MAY keep their true lower bound while widening the upper bound to `<3.0.0`, e.g. `>=1.12.0,<3.0.0`).
- **Boundary Enforcement**: The platform enforces SemVer range checks uniformly at local import, online market install, official-suite status checks, and task-submission / data-generation gates; mismatches fail explicitly with `ECO-COMPAT-001` and surface under `official_suite.incompatible_artifacts` on `/api/admin/health`.
- **Decoupled Software vs. Contract Versions**: Plugin software versions (e.g. `ies.solver.highs@1.16.1`) and device revisions (`r3`) evolve independently; `consumes` / `produces` contract identifiers change only when the public I/O contract itself bumps.
