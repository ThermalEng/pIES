# Deployment and Operations

> Status: Effective Blueprint; Spec Version: `1.2.0`; Governing Spec: [Architecture Constitution](ARCHITECTURE_CONSTITUTION.md)

## Runtime Environment Boundary

Builds, tests, formatting, database migration checks, and browser end-to-end acceptance for pIES run exclusively inside Docker containers; application dependencies MUST NOT be installed on the host, which retains only the Docker engine, source repository, and controlled data directories.

## Unified Deployment Configuration

Control-plane services and ephemeral container execution policies share one TOML deployment configuration file (default `backend/deploy/pies.toml`, mounted at `/app/deploy/pies.toml` inside images), parsed by the composition root at startup into an immutable typed config:

- **Override precedence**: Explicit code argument > mounted file at `PIES_DEPLOY_CONFIG_FILE` > built-in package default; runtime parameters do not accept scattered per-field environment overrides to prevent split configuration maintenance.
- **Single source of defaults**: Task concurrency slots, timeout ceilings, solve and container resource policies, and new-form default values (fetched by the frontend via `GET /api/deployment/defaults`) live solely in this file.
- **Secrets and orchestration**: Database credentials, secrets such as `PIES_SECRET_KEY`, and container port/network wiring continue via environment variables or orchestrator injection and MUST NOT be committed in default repo configs.

## Docker Compose Deployment Architecture (`1.2.0`)

Run from the repository root (pass `--build` whenever source code or `Dockerfile` changes to rebuild affected services):

```bash
docker compose up -d --build
```

Default web entry point is `http://localhost:8080`. Persistent services converge to five core containers:

- `web`: Static frontend and Help Center (`nginx`);
- `backend`: Unified control-plane service—handles synchronous HTTP APIs, authorization and transactions, fast edit-time validation, I/O orchestration, and asynchronous computation scheduling (separating HTTP request threads from background scheduling, large-file I/O, and image builds so requests never block);
- `job_runner`: Container orchestration proxy—exposes solely five fixed business operations (`build_plugin`, `start_stage`, `inspect_stage`, `stop_stage`, `cleanup_stage`) to build plugin images and launch/reap ephemeral network-disabled computation containers under the unified contract;
- `postgres`: Authoritative relational database (task queue, snapshots, progress, and result indices all treat PostgreSQL as authoritative; `redis` is not required for task scheduling).

**Task concurrency configuration**: Actual computation concurrency is bounded by `[worker]` slot ceilings in the deployment config and host container capacity; each computation step executes inside an independent ephemeral network-disabled container cleaned up alongside temporary files after status and valid outputs are persisted, replacing standalone `compute_worker` and `io_worker` daemons; configured `evaluators[]` execute in parallel with fault isolation once solving yields a feasible solution.

**Empty database cold-start note**: On an uninitialized database, a single `backend` control-plane instance creates tables, runs migrations, and seeds built-in identities; if initialization fails, inspect logs and database state first.

### Moving or Renaming the Repository Directory

`docker-compose.yml` pins the Compose project name to `pies`. Before moving or renaming the repository directory, stop existing containers first and rebuild from the new location:

```bash
docker compose down
# Move or rename directory, then run inside the new path:
docker compose up -d --build
```

Persistent data under `./data` moves intact with the repository. If older legacy Compose project names exist, inspect with `docker compose ls -a` and remove stale references via `docker compose -p <old-project> down --remove-orphans`.

## Daily Developer Verification Workflow

1. Build and launch test containers scoped to the change, selecting verification per [Frontend Acceptance Split](frontend.md#browser-exploration-and-automated-regression):
   - **Documentation-only changes**: Build the frontend Help Center and verify TOC links, Markdown parsing, and example tests;
   - **Backend changes**: Run affected modules plus Application/API/scheduling and container execution tests in Docker, using real PostgreSQL when persistence or migrations change;
   - **Frontend or interactive changes**: Run frontend logic tests plus isolated Docker Playwright real-browser regressions (using a separate Compose project name and data volume so dev data stays isolated).
2. Clean up temporary test containers and test-built images (preserving base images) after testing to reclaim disk space.

## Ephemeral Container Isolation and Resource Observation

- **Boundaries drawn at file handoffs and immutable compute nodes**: Ephemeral containers wrap only stages requiring execution isolation, resource caps, or third-party replaceability (`data_generator`, `generator`, `solver`, `evaluator`, and unified `algorithm`); device equation parsing, unit conversion, assembly checks, and shared pure-Python libraries remain reusable libraries without blind container-per-module splitting.
- **Per-step network-disabled container isolation**: Computation stages are launched by `backend` via `job_runner`'s fixed business interface as isolated ephemeral containers: defaulting to `--network=none` with explicit CPU/memory caps and zero access to database/object-storage credentials or host repository directories; each step receives only a read-only `/work/in` mount and read-write `/work/out` mount, following one uniform lifecycle order:

```text
Start container → Isolated execution → Natural exit / Cancel / Timeout → Collect exit status & declared outputs → Persist valid artifacts → Clean up container & temp files
```
- **Separated build/runtime & three-stage network isolation**: Building `pies-plugin-base:latest` and plugins that declare `requirements.txt` allows controlled package installs (using a single `--index-url` for plugin builds); plugins without extra dependencies are built with `--network=none`; `job_runner`'s `build_plugin` operation builds plugin computation images atop the official base image in an isolated execution unit (avoiding blocking HTTP requests or compute scheduling, using simple execution-unit timeout termination without probing Docker SDK private objects, underlying sockets, or response-stream internals), and all plugin self-tests and task executions run strictly with `--network=none`; computation traceability relies on immutable frozen input files, snapshots, and persisted outputs rather than enforcing immutable ephemeral container environments, and temporary cleanup failures log warnings without polluting business outcomes.
- **Fixed business-level container interface**: `backend` and all ephemeral computation containers MUST NOT mount `/var/run/docker.sock` directly; container orchestration converges exclusively on `job_runner`'s five fixed business operations without forwarding raw Docker options or arbitrary host paths.
- **Resource limits and OOM observation**: The platform imposes no hardcoded uniform memory cap; operators configure container limits and deployment policies to match host capacity. CPU/memory limits and `State.OOMKilled` status are read from container metadata for display in task details; unreadable metrics report as unknown without blocking execution. When confirmed OOM or `MemoryError` occurs, the task fails explicitly as resource exhausted and releases its slot without auto-retrying under identical limits or altering model/precision.

## Production Security Baseline

Before going live in production, verify:

1. Configure a strong, unique `PIES_SECRET_KEY`;
2. Inject a randomized initial admin password and rotate it on first sign-in;
3. Replace all default database credentials so development passwords never enter production;
4. Enable HTTPS at a trusted reverse proxy and restrict external access to Postgres, Redis, object storage, `job_runner`, and internal admin ports;
5. Establish data directory, volume sizing, backup cadence, and restore drill ownership.

## Pre-Release Database & Deployment Evolution Policy

Prior to formal product release, architectural simplifications (such as removing standalone `task_leases` tables and startup database triggers) do not maintain dual schemas or legacy upgrade compatibility layers:

1. **Rebuild development databases cleanly**: When schema models change before release, stop containers, clear obsolete development database volumes/directories, and let a single `backend` control-plane cold start initialize tables, migrations, and built-in identities cleanly.
2. **Build the plugin base image and start the Docker Compose stack**: Run `docker compose up -d --build` directly from the repository root; the one-shot `plugin_base` service automatically builds `pies-plugin-base:latest` from `docker/Dockerfile.plugin-base` (pre-installed with `numpy`, `highspy==1.16.1`, `highspy-extras==1.16.1`, and `pyyaml`, with zero pIES private SDK or `iesplan` domain code and no preset runner `ENTRYPOINT`), while the `backend` image bundles the offline official suite at `/app/official-suite/` (`PIES_OFFICIAL_SUITE_DIR`), installing official base device prototypes through the standard import path on first startup alongside official base data generators and core solving and evaluation plugins through the standard build and offline self-test pipeline.

   When upgrading a deployment that initialized the four official plugins, the first startup enables the 11 base devices for existing members and preserves each member's plugin settings.
3. **Optional standalone `market/` & `market_gateway/` services**: Deploy static `market/` assets and stateless `market_gateway/` independently when online browsing or submissions are needed, then set `market_mode = "online"` under `/admin/ecosystem`.
4. **Single-active-version upgrade policy**: Only **1 current active version** is retained per `(kind, stable_id)` without platform cross-version compatibility shims; upgrades/uninstallations replace or disable the active entry directly and clean up old images on a best-effort basis without guaranteeing completion of queued/in-flight stages whose required image was removed.

## Health Checks, Backup, Upgrade, and Rollback

- **Separating health, readiness, and admin diagnostics**: `healthz` reports process liveness only; `readyz` aggregates checks across database, storage, and `job_runner` reachability; `GET /api/admin/health` additionally exposes schema migration state (`migrations`) and official suite convergence/compatibility status (`official_suite`, including admin-disabled official artifacts and incompatible installed artifacts). Troubleshoot hierarchically along `container status → healthz → failing readyz check → /api/admin/health → module logs (correlated by request/task/attempt ID)`.
- **Single-node atomic backup, restore, upgrade & rollback CLI (`scripts/pies-ops.sh` / `scripts/pies-ops.ps1`)**:
  - Requires zero host Python/DB client dependencies (Docker + Docker Compose v2 and native `tar` only). Both Linux/macOS (compatible with macOS default Bash 3.2) and Windows (PowerShell 5.1/7+) produce interchangeable **`ies.ops-backup@1.0.0`** archives containing `manifest.json`, a PostgreSQL custom-format dump (`db.dump`), `/data/objects` (`objects.tar.gz`), `.env`, and optional host `pies.toml` (via `--deploy-config` / `-DeployConfig`), accompanied by an outer `.sha256` file while excluding rebuildable `/data/stages` and `/data/redis`.
  - **Linux / macOS (Bash) examples**:

```bash
# 1. Consistent backup (briefly pauses web+backend to freeze writes, then resumes & checks /api/readyz)
bash scripts/pies-ops.sh backup --keep 7

# 2. Read-only archive verification (outer .sha256 + manifest.json + objects.tar.gz + pg_restore --list)
bash scripts/pies-ops.sh verify backups/pies-backup-<timestamp>-<version>.tar.gz

# 3. Consistent restore (restores .env early on empty host -> auto pre-restore snapshot -> single-transaction DB drop+restore -> atomic /data/objects swap)
bash scripts/pies-ops.sh restore backups/pies-backup-<timestamp>-<version>.tar.gz

# 4. Upgrade to a release tag or latest master (auto pause-write backup + keep pies-rollback-* app & plugin images + rebuild & verify)
bash scripts/pies-ops.sh upgrade --tag <new-version-tag> --auto-rollback
# Or upgrade to latest master:
bash scripts/pies-ops.sh upgrade --branch master --auto-rollback

# 5. Manual rollback to pre-upgrade version (add --yes to skip confirmation)
bash scripts/pies-ops.sh rollback
```

  - **Windows (PowerShell) examples**:

```powershell
# 1. Consistent backup
powershell -ExecutionPolicy Bypass -File .\scripts\pies-ops.ps1 backup -Keep 7

# 2. Read-only archive verification
powershell -ExecutionPolicy Bypass -File .\scripts\pies-ops.ps1 verify -Archive .\backups\pies-backup-<timestamp>-<version>.tar.gz

# 3. Consistent restore (add -RestoreEnv to overwrite existing .env, and -DeployConfig to restore host pies.toml)
powershell -ExecutionPolicy Bypass -File .\scripts\pies-ops.ps1 restore -Archive .\backups\pies-backup-<timestamp>-<version>.tar.gz

# 4. Upgrade to a release tag or latest master
powershell -ExecutionPolicy Bypass -File .\scripts\pies-ops.ps1 upgrade -Tag <new-version-tag> -AutoRollback
# Or upgrade to latest master:
powershell -ExecutionPolicy Bypass -File .\scripts\pies-ops.ps1 upgrade -Branch master -AutoRollback

# 5. Manual rollback to pre-upgrade version (add -Yes to skip confirmation)
powershell -ExecutionPolicy Bypass -File .\scripts\pies-ops.ps1 rollback
```

  - **Git repository prerequisite**: `pies-ops upgrade` requires a Git repository. If `git` was not available during initial installation and the script extracted a source archive, back up your data first (via `pies-ops backup` or preserving `data/` and `.env`), then re-clone or replace the code directory and run `docker compose up -d --build`.

- **Forward-only versioned migrations & downgrade guard**:
  - Database upgrades are managed by the lightweight idempotent runner (`iesplan.migrations` + `schema_migrations` table) inside a single startup transaction. Forward migration scripts are kept bounded and retired over time rather than maintaining fragile database `downgrade` code.
  - Starting older code against a newer migrated database fails fast with `FutureMigrationError`, instructing operators to restore a matching snapshot via `pies-ops rollback` / `restore`; upgrading directly from a database older than the minimum supported baseline fails fast with `UnsupportedUpgradePathError`.
- **Incremental official-suite convergence on restart**: `bootstrap_official_suite()` compares declared `/app/official-suite/manifest.json` metadata (`version`/`revision` and `compatibility.pies`) at startup—skipping per-artifact installation and plugin builds when unchanged, and incrementally installing newly added official artifacts or upgrading/refreshing changed active `offline_import` items without ever resurrecting admin-disabled artifacts or overriding per-user enablement preferences.
- **Upgrade and recovery drills**: Recovery drills MUST verify representative projects, task snapshots, and sealed results through normal public read APIs (`GET /api/projects`, task results, and `/api/admin/health`) rather than patching raw disk paths.
