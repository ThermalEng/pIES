# Public Contract Compatibility and Data Migration Policy

> Status: Effective Specification; Spec Version: `1.0.0`; Governing Spec: [Architecture Constitution](ARCHITECTURE_CONSTITUTION.md) (`1.31.0`)

This page is the **sole authoritative** specification governing product versioning, public contract freeze boundaries, data upgrade/migration guarantees, and third-party artifact compatibility starting with the `2.0.0` general public release.

## 1. Product Semantic Versioning (`MAJOR.MINOR.PATCH`)

| Segment | Trigger | Compatibility Guarantee |
|---|---|---|
| `MAJOR` (e.g. `2.0.0 → 3.0.0`) | ADR-approved breaking public contract change, core architectural overhaul, or retirement of required migration prerequisites | Breaking changes allowed; MUST ship with an explicit upgrade window, retired baseline list, and migration guide |
| `MINOR` (e.g. `2.0.0 → 2.1.0`) | Backward-compatible features, optional fields, new public units, or new built-in device/plugin capabilities | Preserves compatibility for public files, HTTP APIs, editable drafts, frozen evidence, and third-party artifacts within the same major line |
| `PATCH` (e.g. `2.0.0 → 2.0.1`) | Bug fixes, performance improvements, copy corrections, and security hardening | Introduces no new required public fields or breaking behavior changes |

The product version is anchored to package metadata (`backend/pyproject.toml` as the primary product version source, kept synchronized across all workspace subpackages) and remains strictly distinct from file contract `schema_version`, third-party solver software versions (e.g. HiGHS `1.16.1`), and device prototype revisions (e.g. `r3`).

## 2. Frozen Public Contract Baseline (`"1.0.0"`)

`2.0.0` formally freezes all **14 contract assets** under `contracts/schemas/` (**13 public JSON Schemas + 1 platform engineering semantics data file**) at the `schema_version: "1.0.0"` stable baseline:

- **13 Public JSON Schemas (`schema_version: "1.0.0"`)**:
  - Devices & Data Generation: `ies.device-model`, `ies.data-generator-input`
  - Computation & Evaluation: `ies.calculation-config`, `ies.solver-bundle`, `ies.variable-map` (`variable-map-header-1.0.0.schema.json`), `ies.primal-solution`, `ies.engineering-solution`, `ies.financial-evaluation`, `ies.evaluation-report`
  - Ecosystem & Market: `ies.algorithm-plugin`, `ies.market-index`, `ies.market-submission`, `ies.publishers`
- **1 Platform Engineering Semantics Data File (`schema_version: "1.0.0"`)**: `ies.platform-semantics` (`platform-semantics-1.0.0.json`)

Outside `contracts/schemas/`, standalone public file and archive contracts are likewise frozen at the `"1.0.0"` baseline:

- **CSV Time-Series Headers (`# schema` / `# schema_version: 1.0.0`)**: `ies.device-data`, `ies.price-series`
- **Offline Project Package**: `ies.project-package` (manifest uses `format_version: "1.0.0"`)
- **Single-Node Ops Archive**: `ies.ops-backup` (manifest uses `schema_version: "1.0.0"`)

### Evolution Rules Within a Major Line (`2.x`)

- **Permitted**: Adding backward-compatible optional fields, carrying extensions under namespaced `extensions` keys, expanding the public unit vocabulary, or adding read-only response fields / new endpoints.
- **Prohibited**: Removing or renaming frozen required fields, tightening previously valid value domains, altering existing physical unit dimensions or financial bases, or masking invalid input via silent legacy aliases, response unions, or fallback parsing.
- **When `schema_version` Bumps**: Only an ADR-approved breaking contract overhaul bumps the affected `schema_version` to `"2.0.0"` alongside a product MAJOR release. Unknown or incompatible inputs always fail explicitly against the current schema and domain rules.

## 3. Data Compatibility Tiers and Lifecycle Boundaries

| Data Artifact | Public Release Upgrades (`2.0.0 → later public releases`) | Downgrade & Traceability Semantics |
|---|---|---|
| **PostgreSQL Database Schema** | Forward-only idempotent migrations chained per public release segment (multi-hop upgrades run every intermediate release segment sequentially); fresh empty databases create current tables directly and stamp the active baseline watermark | **No automatic down-migrations**; older code against a newer DB is hard-blocked by `FutureMigrationError`; existing databases older than `MIN_UPGRADE_FROM` (currently `2.0.0`, with unpublished `1.x` scripts retired) fail fast with `UnsupportedUpgradePathError` |
| **Editable Project Drafts, Configs & Datasets** | Remain loadable and editable across releases; when a public contract retires a feature, the release migration converts or flags affected drafts explicitly with a structured migration notice rather than keeping runtime compatibility shims | Snapshot via `pies-ops backup` before upgrades; roll back via `pies-ops rollback` (or `restore` paired with matched images) |
| **Offline Project Packages (`*.zip`)** | Packages exported within the same major line import with deterministic validation and `dataset_id` remapping | Missing required fields or contract violations fail explicitly at import boundaries without silently dropping data |
| **Immutable Historical Snapshots & Evidence (`CalcSnapshot` / `Evidence` / `ProjectVersion` / Exports)** | Retained read-only forever; migration scripts MUST NEVER mutate historical snapshots or evidence | **Never rewritten from current drafts**; re-solving with newer solvers or plugins is not promised to reproduce bit-identical floating-point values |

### Release-Segment Forward Migration Mechanism (Option A)

- **Public `2.0.0` baseline & single-source prerequisite**: `2.0.0` is the first public baseline; unpublished `1.x` pilot migration scripts are retired (their IDs remain registered in `RETIRED_MIGRATION_VERSIONS`, and live `v2.0.0` databases satisfy the `2.0.0` prerequisite via their terminal sentinel row). `MIN_UPGRADE_FROM` and the ordered release chain live in one single source of truth under `iesplan.migrations`, driving Python guards and exposed via `python -m iesplan.migrations --print-min-upgrade-from` for build and upgrade workflows.
- **Rolling unreleased accumulation & pre-release freeze**: During development, any PR changing database schema, constraints, or persisted JSON/YAML contracts appends an idempotent step to the version-agnostic rolling bucket (`next_release`) without coupling to an undecided next version number. Before tagging a public release, accumulated steps are reviewed, consolidated, frozen into an immutable release module, and the rolling bucket is reset empty (enforced by `python -m iesplan.migrations --verify-release-ready`).
- **Multi-hop safety & preflight checks**: Release migration modules MUST use raw SQL and pure JSON manipulation—never importing evolving domain ORM models—so chaining multiple release segments stays deterministic. Operators and upgrade scripts can run `python -m iesplan.migrations --precheck` (read-only guard, in-flight task drain, and affected-draft notices) before mutating the database, and observe status read-only via the `migrations` block of `GET /api/admin/health`.

## 4. Upgrade and Rollback Operational Boundaries

Single-host Docker upgrades, backups, and rollbacks run uniformly through `scripts/pies-ops.sh` (Linux/macOS), `scripts/pies-ops.ps1` (Windows), or the in-app **Settings → System Version & Updates** one-click upgrade entry in prebuilt image deployments (see [Deployment and Operations](deployment.md) for architecture and CLI usage):

1. **Mandatory Pre-Upgrade Backup & Pre-Pull Separation**: CLI `pies-ops upgrade` and browser one-click upgrades share the exact same contract—in image mode, target images are pre-pulled online before pausing writes, creating a consistent `ies.ops-backup@1.0.0` archive (covering PostgreSQL custom dump, `/data/objects`, `.env` / deploy config, and outer `.sha256`), and tagging rollback images for both application services and ready plugins; when the target image's `fun.maopao.pies.compose-schema` exceeds the local compose schema, browser auto-upgrade refuses to overwrite `docker-compose.yml` and defers to terminal instructions.
2. **Rollback vs. Standalone Restore Boundaries**: Operators MUST NOT roll back application code/images alone against an already migrated database; note also that recovery across database, object storage, and container images is not a single cross-subsystem ACID transaction:
   - **`pies-ops rollback`**: Designed to undo the most recent `pies-ops upgrade`—it restores the matched application and ready plugin images from the `pies-rollback-*` tags saved during upgrade, then runs a single-transaction database restore and replaces `/data/objects` (existing `.env` / deploy config is preserved by default);
   - **`pies-ops restore`**: Restores only the database (single transaction), `/data/objects`, and optional config (overwritten only when `--restore-env` / `-RestoreEnv` is passed) from a given archive and **does not switch application or plugin images** (missing plugin images emit warnings only). When running standalone `restore` across versions, operators MUST switch back to matching application and plugin images separately.
3. **Incremental Official Suite Convergence**: On startup after upgrade, built-in suite convergence installs newly introduced official artifacts and refreshes changed active built-in artifacts based on declared `(version/revision, compatibility.pies)` metadata while enforcing three invariants:
   - **Never resurrects** official artifacts explicitly disabled by an administrator;
   - **Never overwrites** non-built-in replacements installed via local upload or online market;
   - **Preserves per-user** device and plugin enablement preferences.

## 5. Third-Party Device Prototype and Algorithm Plugin Compatibility

- **Declaring `compatibility.pies`**: All algorithm plugins (`plugin.yaml` / `meta.yaml`) and any device prototype package submitted to the public market or shipping a `meta.yaml` MUST declare an explicit SemVer range (recommended `>=2.0.0,<3.0.0`; artifacts proven compatible with earlier `1.x` contracts MAY keep their true lower bound while widening the upper bound to `<3.0.0`, e.g. `>=1.12.0,<3.0.0`). Local-only `.device.zip` uploads MAY omit `meta.yaml` per [Device Model YAML and Prototype Package](formats/device-model-yaml.md).
- **Boundary Rejection vs. Post-Upgrade Inventory Warnings**:
  - **Import / Install / Gate Rejection**: Local uploads (when carrying `meta.yaml` or plugin manifests), online market installs, and task-submission / data-generation gates enforce `compatibility.pies` and fail immediately with `ECO-COMPAT-001` on mismatch; rejected uploads are never persisted and do not appear on the health page.
  - **Post-Upgrade Inventory Warnings**: `official_suite.incompatible_artifacts` on `GET /api/admin/health` reports only **already-installed artifacts in `ready` state** whose `compatibility.pies` no longer matches the running platform version (for example, legacy artifacts remaining after a major upgrade).
- **Decoupled Software vs. Contract Versions**: Plugin software versions (e.g. `ies.solver.highs@1.16.1`) and device revisions (`r3`) evolve independently; `consumes` / `produces` contract identifiers change only when the public I/O contract itself bumps.
