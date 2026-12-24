# Deployment and Operations

> Status: Effective Blueprint; Spec Version: `1.3.0`; Governing Spec: [Architecture Constitution](ARCHITECTURE_CONSTITUTION.md)

## Runtime Environment Boundary

Builds, tests, formatting, database migration checks, and browser end-to-end acceptance for pIES run exclusively inside Docker containers; application dependencies MUST NOT be installed on the host, which retains only the Docker engine, deployment configuration (or source repository during development), and controlled data directories.

## Unified Deployment Configuration

Control-plane services and ephemeral container execution policies share one TOML deployment configuration file (default `backend/deploy/pies.toml`, mounted at `/app/deploy/pies.toml` inside images), parsed by the composition root at startup into an immutable typed config:

- **Override precedence**: Explicit code argument > mounted file at `PIES_DEPLOY_CONFIG_FILE` > built-in package default; runtime parameters do not accept scattered per-field environment overrides to prevent split configuration maintenance.
- **Single source of defaults**: Task concurrency slots, timeout ceilings, solve and container resource policies, and new-form default values (fetched by the frontend via `GET /api/deployment/defaults`) live solely in this file.
- **Secrets and orchestration**: Database credentials, secrets such as `PIES_SECRET_KEY`, image registry/version selections, and container port/network wiring continue via environment variables or orchestrator injection and MUST NOT be committed in default repo configs.

## Dual Docker Compose Architecture (`1.3.0`)

To deliver zero-build fast startup for end users alongside rapid local iteration for developers, pIES explicitly separates **prebuilt image distribution Compose** from **source-build development Compose**, sharing the same five-container runtime topology (default web entry `http://localhost:8080`, pinned Compose project name `pies`):

- **Release Distribution Compose (`deploy/docker-compose.release.yml`, installed as `docker-compose.yml` in the user directory)**:
  - **Pure `image:` references with zero `build:` stanzas**—end users need neither `git` nor cloned source trees, keeping the host directory minimal (`docker-compose.yml`, `.env`, `scripts/pies-ops.*`, and `./data`);
  - All 6 runtime images are parameterized via `${PIES_IMAGE_PREFIX}` (the 4 first-party images), `${PIES_INFRA_PREFIX}` (`postgres:16-alpine` / `redis:7-alpine`), and `${PIES_VERSION}`, and required secrets (`PIES_DB_PASSWORD`, `PIES_SECRET_KEY`, `PIES_DEFAULT_ADMIN_PASSWORD`) MUST be explicitly provided in `.env` (never falling back to public dev defaults);
  - Run `docker compose up -d` directly inside the deploy directory containing `docker-compose.yml` and `.env` (if invoking from another directory, explicitly set `PIES_HOST_DEPLOY_DIR` and `PIES_JOB_RUNNER_HOST_STAGE_ROOT` alongside `--project-directory`);
  - The one-shot `plugin_base` service pulls `${PIES_IMAGE_PREFIX}/pies-plugin-base:${PIES_VERSION}`, and `job_runner` consumes the exact same reference via `PIES_JOB_RUNNER_PLUGIN_BASE_IMAGE` and `PIES_JOB_RUNNER_REQUIRED_IMAGES`, allowing plain `docker compose up -d` to bootstrap the offline official suite without wrapper scripts;
  - Declares `PIES_COMPOSE_SCHEMA_VERSION=1` and `PIES_AUTO_UPGRADE_ENABLED=true`, passing the controlled host deploy directory path to `job_runner` via `PIES_JOB_RUNNER_HOST_DEPLOY_DIR` for in-app one-click upgrades.
- **Development Build Compose (repository root `docker-compose.yml`)**:
  - Serves local source development and CI regressions (with `build:` stanzas, targeting `backend`'s `test` stage by default, and keeping in-app auto-upgrade disabled); run `docker compose up -d --build` whenever source code or Dockerfiles change.

Persistent services converge to five core containers (plus the one-shot `plugin_base` initializer):

- `web`: Static frontend, built-in Help Center, and official MCP Skill bundle (`nginx`);
- `backend`: Unified control-plane service—handles synchronous HTTP APIs, authorization and transactions, fast edit-time validation, I/O orchestration, asynchronous computation scheduling, and admin update checks (separating HTTP request threads from background scheduling, large-file I/O, and image builds so requests never block);
- `job_runner`: Container orchestration proxy—exposes solely fixed controlled operations (plugin builds/cleanup `build_plugin` / `delete_plugin_image`, ephemeral computation stages `start_stage` / `inspect_stage` / `stop_stage` / `cleanup_stage`, and controlled system upgrades `start_system_upgrade` / `inspect_system_upgrade` in release image mode) to build plugin images, launch/reap ephemeral network-disabled computation containers, and launch an isolated one-shot updater container when explicitly triggered by an administrator;
- `postgres`: Authoritative relational database (task queue, snapshots, progress, and result indices all treat PostgreSQL as authoritative);
- `redis`: Rebuildable runtime cache (not an authoritative dependency for task scheduling).

**Task concurrency configuration**: Actual computation concurrency is bounded by `[worker]` slot ceilings in the deployment config and host container capacity; each computation step executes inside an independent ephemeral network-disabled container cleaned up alongside temporary files after status and valid outputs are persisted, replacing standalone `compute_worker` and `io_worker` daemons; configured `evaluators[]` execute in parallel with fault isolation once solving yields a feasible solution.

**Empty database cold-start note**: On an uninitialized database, a single `backend` control-plane instance creates tables, runs migrations, and seeds built-in identities; if initialization fails, inspect logs and database state first.

### Moving or Renaming the Deployment Directory

Both Compose files pin the Compose project name to `pies`. Before moving or renaming the deployment directory, stop existing containers first and restart from the new path:

```bash
docker compose down
# Move or rename directory, then run inside the new path (add --build in source dev mode):
docker compose up -d
```

Persistent data under `./data` moves intact with the directory. If older legacy Compose project names exist, inspect with `docker compose ls -a` and remove stale references via `docker compose -p <old-project> down --remove-orphans`.

## Prebuilt Multi-Registry Distribution and Release Pipeline

### Dual Domestic & Global Registry Topology (Multi-Arch)

pIES publishes unauthenticated public container images across paired China-mainland and global registries as **`linux/amd64` + `linux/arm64`** multi-arch OCI Image Indexes (covering x86_64 servers/PCs, Apple Silicon Macs, and ARM Linux):

| Role | Registry | Repository Prefix (2-Segment) | Hosted Images |
|---|---|---|---|
| **China Primary** | Tencent Cloud TCR (Personal) | `ccr.ccs.tencentyun.com/pies` | `pies-backend`, `pies-web`, `pies-job-runner`, `pies-plugin-base`, `postgres`, `redis` |
| **China Backup** | Alibaba Cloud ACR (Hangzhou Personal) | `crpi-ty6fp8mdtqs2ifv2.cn-hangzhou.personal.cr.aliyuncs.com/pies` | `pies-backend`, `pies-web`, `pies-job-runner`, `pies-plugin-base`, `postgres`, `redis` |
| **Global Primary** | GitHub Container Registry (GHCR) | `ghcr.io/thermaleng` | `pies-backend`, `pies-web`, `pies-job-runner`, `pies-plugin-base` |
| **Global Backup** | Docker Hub | `docker.io/wcysylmc666` | `pies-backend`, `pies-web`, `pies-job-runner`, `pies-plugin-base` |

- **Self-hosted domestic infra mirrors**: `postgres:16-alpine` and `redis:7-alpine` are synced losslessly as multi-arch images to TCR and ACR via `.github/workflows/sync-base-images.yml`, so China-mainland installs pull all 6 images from reliable commercial cloud registries with zero reliance on unstable public Docker Hub mirrors; global installs pull official `postgres:16-alpine` and `redis:7-alpine` directly.
- **Client fallback order**: China mode (`cn`) falls back along `TCR → ACR → GHCR`; global mode (`global`) falls back along `GHCR → Docker Hub`. Third-party plugins declaring extra `requirements.txt` continue using `PIES_PIP_INDEX_URL` in `.env` when a China PyPI mirror is desired.

### Release Pipeline (Build Once, Sync Everywhere)

The release pipeline (`.github/workflows/release-images.yml`) **triggers only on official `v*` tags (or manual `workflow_dispatch`)** and builds once to keep SHA256 digests bit-identical across all four registries:

1. **Native dual-arch parallel builds**: Build all 4 first-party images natively on `ubuntu-latest` (`linux/amd64`) and `ubuntu-24.04-arm` (`linux/arm64`) and push by digest to GHCR (with `provenance: false` and `sbom: false` to guarantee OCI manifest compatibility on domestic personal registries);
2. **Merge multi-arch candidate index**: Combine both architectures via `docker buildx imagetools create` under a GHCR candidate tag;
3. **Pure-image cold-start smoke gate**: An isolated job pulls the candidate images using only `deploy/docker-compose.release.yml` on an empty database and verifies `/api/readyz` readiness plus full offline official-suite self-tests;
4. **Promote tags & lossless multi-registry sync**: Once verified, publish both `vX.Y.Z` and `latest` on GHCR and copy the multi-arch index losslessly to TCR, ACR, and Docker Hub via `skopeo copy --all` (with retries against transient cross-border network blips).

### Layering Standards for Minimal Upgrade Downloads

To keep routine minor/patch upgrades around **5–15 MB** of incremental downloads, all four Dockerfiles follow strict layering discipline:

1. **Shared pinned Python base across images**: `backend/Dockerfile`, `job_runner/Dockerfile`, and `docker/Dockerfile.plugin-base` pin the exact same `python:3.12-slim` multi-arch digest (`PYTHON_BASE_IMAGE`) so hosts share one OS + Python foundation without floating-tag drift, paired with cross-tag Registry BuildKit caches across independent releases;
2. **`backend/Dockerfile` split into `runtime` and `test` stages**:
   - Release images build strictly `target: runtime`, excluding `dev` dependencies (`pytest`, `ruff`, `docker` SDK, `highspy`) and `backend/tests/` (~100–200 MB lighter with a cleaner runtime boundary); CI and local test flows continue using `target: test`;
   - **Prohibited**: running `pip install --upgrade pip` inside dependency layers (upstream pip bumps invalidate the entire heavyweight dependency layer cache across releases);
   - Order layers from least to most volatile: `python:3.12-slim` + `libpq5` → heavyweight scientific dependencies (`numpy`, `scipy`, `psycopg[binary]`, `openpyxl`) → lightweight web/framework dependencies → `contracts/` + `manual/` + offline `official-suite/` → application source `backend/iesplan/` + `backend/deploy/` + `pip install --no-deps .`;
3. **Zero-download unchanged services**: `docker/Dockerfile.plugin-base` separates `numpy`/`pyyaml` from `highspy`/`highspy-extras`; `pies-job-runner` changes infrequently and hits local layer cache cleanly on routine app releases;
4. **`pies-web` static layering**: `frontend/Dockerfile` copies `nginx.conf` and legal notices before compiled `dist/` assets so frontend updates pull only a few megabytes.

### Standard OCI Version Labels (Direct Registry Checks, Zero Website Coupling)

Release builds embed standard and namespaced OCI labels on `pies-backend`:

- `org.opencontainers.image.version`: Semantic product version (e.g. `2.1.0`);
- `org.opencontainers.image.created`: ISO 8601 UTC build timestamp;
- `fun.maopao.pies.release-tag`: Git release tag (e.g. `v2.1.0`);
- `fun.maopao.pies.compose-schema`: Compose topology compatibility integer string (currently `"1"`);
- `fun.maopao.pies.min-upgrade-from`: Minimum running product version allowed to upgrade directly to this release (currently `"2.0.0"`, enabling pre-pull skip-upgrade guards when obsolete migrations are retired).

**Registry-authoritative update detection & version pinning**:

- Static bootstrap files on `pies.maopao.fun` (`install.sh`, `install.ps1`, `docker-compose.yml`, `pies-ops.*`) stay decoupled from routine releases and rarely change;
- Update checks query the user's configured Docker registry directly via standard OCI Distribution v2 anonymous Bearer auth (`manifests/latest` + config blob Labels—2–3 lightweight read-only HTTP requests totaling <5 KB, downloading zero layers). Users are notified **only after the target registry actually has the new image**, eliminating tag-vs-sync race conditions and working natively with private registries;
- Fresh installs pull `:latest`, inspect local `fun.maopao.pies.release-tag`, pin `PIES_VERSION=vX.Y.Z` into `.env`, and tag local images as `:vX.Y.Z` (zero extra traffic) so accidental `docker compose pull` never silently upgrades without a backup.

## Daily Developer Verification Workflow

1. Build and launch test containers scoped to the change, selecting verification per [Frontend Acceptance Split](frontend.md#browser-exploration-and-automated-regression):
   - **Documentation-only changes**: Build the frontend Help Center and verify TOC links, Markdown parsing, and example tests;
   - **Backend changes**: Run affected modules plus Application/API/scheduling and container execution tests in Docker, using real PostgreSQL when persistence or migrations change;
   - **Frontend or interactive changes**: Run frontend logic tests plus isolated Docker Playwright real-browser regressions (using a separate Compose project name and data volume so dev data stays isolated);
   - **Image & Compose changes**: Verify cold-start readiness against both development `docker-compose.yml` and release `deploy/docker-compose.release.yml`.
2. Clean up temporary test containers and test-built images (preserving base images) after testing to reclaim disk space.

## Ephemeral Container Isolation and Resource Observation

- **Boundaries drawn at file handoffs and immutable compute nodes**: Ephemeral containers wrap only stages requiring execution isolation, resource caps, or third-party replaceability (`data_generator`, `generator`, `solver`, `evaluator`, and unified `algorithm`); device equation parsing, unit conversion, assembly checks, and shared pure-Python libraries remain reusable libraries without blind container-per-module splitting.
- **Per-step network-disabled container isolation**: Computation stages are launched by `backend` via `job_runner`'s fixed business interface as isolated ephemeral containers: defaulting to `--network=none` with explicit CPU/memory caps and zero access to database/object-storage credentials or host repository directories; each step receives only a read-only `/work/in` mount and read-write `/work/out` mount, following one uniform lifecycle order:

```text
Start container → Isolated execution → Natural exit / Cancel / Timeout → Collect exit status & declared outputs → Persist valid artifacts → Clean up container & temp files
```
- **Separated build/runtime & three-stage network isolation**: Building `pies-plugin-base` and plugins that declare `requirements.txt` allows controlled package installs (using a single `--index-url` for plugin builds); plugins without extra dependencies are built with `--network=none`; `job_runner`'s `build_plugin` operation builds plugin computation images atop the official base image in an isolated execution unit (avoiding blocking HTTP requests or compute scheduling, using simple execution-unit timeout termination without probing Docker SDK private objects, underlying sockets, or response-stream internals), and all plugin self-tests and task executions run strictly with `--network=none`; computation traceability relies on immutable frozen input files, snapshots, and persisted outputs rather than enforcing immutable ephemeral container environments, and temporary cleanup failures log warnings without polluting business outcomes.
- **Fixed business-level container interface**: `backend` and all ephemeral computation containers MUST NOT mount `/var/run/docker.sock` directly; container orchestration converges exclusively on `job_runner`'s fixed controlled operations without forwarding raw Docker options or arbitrary host paths.
- **Resource limits and OOM observation**: The platform imposes no hardcoded uniform memory cap; operators configure container limits and deployment policies to match host capacity. CPU/memory limits and `State.OOMKilled` status are read from container metadata for display in task details; unreadable metrics report as unknown without blocking execution. When confirmed OOM or `MemoryError` occurs, the task fails explicitly as resource exhausted and releases its slot without auto-retrying under identical limits or altering model/precision.

## Production Security Baseline

Before going live in production, verify:

1. Configure a strong, unique `PIES_SECRET_KEY`;
2. Inject a randomized initial admin password and rotate it on first sign-in;
3. Replace all default database credentials so development passwords never enter production;
4. Enable HTTPS at a trusted reverse proxy and restrict external access to Postgres, Redis, object storage, `job_runner`, and internal admin ports;
5. Establish data directory, volume sizing, backup cadence, and restore drill ownership.

## Startup Initialization & Ecosystem Deployment Policy

1. **Empty database cold start & dev rebuild**: On an empty database, a single `backend` control-plane instance creates tables, runs migrations, and seeds built-in identities; in development, stop containers and clear disposable test database directories when rebuilding cleanly.
2. **Plugin base image & offline official suite**: Whether pulling prebuilt `pies-plugin-base` in release mode or building locally in dev mode, once the one-shot `plugin_base` service finishes, `backend`'s bundled `/app/official-suite/` (`PIES_OFFICIAL_SUITE_DIR`) installs official base device prototypes through the standard import path and builds/self-tests official data generators, core solver, and evaluator plugins strictly offline.
3. **Optional standalone `market/` & `market_gateway/` services**: Deploy static `market/` assets and stateless `market_gateway/` independently when online browsing or submissions are needed, then set `market_mode = "online"` under **Extensions → Sources & Approval** (`/custom?tab=admin`; legacy `/admin/ecosystem` redirects here).
4. **Single-active-version upgrade policy**: Only **1 current active version** is retained per `(kind, stable_id)` without platform cross-version compatibility shims; upgrades/uninstallations replace or disable the active entry directly and clean up old images on a best-effort basis without guaranteeing completion of queued/in-flight stages whose required image was removed.

## Health Checks, Backup, Upgrade, Rollback & In-App Auto-Upgrade

### Health Checks and Layered Diagnostics

`healthz` reports process liveness only; `readyz` aggregates checks across database, storage, and `job_runner` reachability; `GET /api/admin/health` additionally exposes schema migration state (`migrations`) and official suite convergence/compatibility status (`official_suite`, including admin-disabled official artifacts and incompatible installed artifacts). Troubleshoot hierarchically along `container status → healthz → failing readyz check → /api/admin/health → module logs (correlated by request/task/attempt ID)`.

### Single-Node Atomic Ops CLI (`scripts/pies-ops.sh` / `scripts/pies-ops.ps1`)

- Requires zero host Python/DB client dependencies (Docker + Docker Compose v2 and native `tar` only). Both Linux/macOS (compatible with macOS default Bash 3.2) and Windows (PowerShell 5.1/7+) produce interchangeable **`ies.ops-backup@1.0.0`** archives containing `manifest.json`, a PostgreSQL custom-format dump (`db.dump`), `/data/objects` (`objects.tar.gz`), `.env`, and optional host `pies.toml` (via `--deploy-config` / `-DeployConfig`), accompanied by an outer `.sha256` file while excluding rebuildable `/data/stages` and `/data/redis`.
- **Automatic deployment mode detection**:
  - **Prebuilt image mode (default, zero Git dependency)**: `pies-ops upgrade --tag <vX.Y.Z> --auto-rollback` pre-pulls target images online before pausing writes, tags rollback images (`pies-rollback-*`), creates a consistent pre-upgrade snapshot, updates `PIES_VERSION` in `.env`, brings up the updated stack via `docker compose up -d`, and verifies `/api/readyz` (automatically rolling back on failure);
  - **Source development mode**: When `.git` and `backend/Dockerfile` are present, `--tag` / `--branch` git checkout + `--build` remains supported.
- **Linux / macOS (Bash) examples**:

```bash
# 1. Consistent backup (briefly pauses web+backend to freeze writes, then resumes & checks /api/readyz)
bash scripts/pies-ops.sh backup --keep 7

# 2. Read-only archive verification (outer .sha256 + manifest.json + objects.tar.gz + pg_restore --list)
bash scripts/pies-ops.sh verify backups/pies-backup-<timestamp>-<version>.tar.gz

# 3. Consistent restore (restores .env early on empty host -> auto pre-restore snapshot -> single-transaction DB drop+restore -> atomic /data/objects swap)
bash scripts/pies-ops.sh restore backups/pies-backup-<timestamp>-<version>.tar.gz

# 4. Upgrade to a release tag (no Git required in image mode; pre-pulls before pausing writes)
bash scripts/pies-ops.sh upgrade --tag <new-version-tag> --auto-rollback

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

# 4. Upgrade to a release tag
powershell -ExecutionPolicy Bypass -File .\scripts\pies-ops.ps1 upgrade -Tag <new-version-tag> -AutoRollback

# 5. Manual rollback to pre-upgrade version (add -Yes to skip confirmation)
powershell -ExecutionPolicy Bypass -File .\scripts\pies-ops.ps1 rollback
```

### In-App Update Alerts and One-Click Settings Upgrade

For prebuilt image deployments, pIES provides an administrator-only browser update check and controlled one-click upgrade loop:

1. **Authorization & Mode Boundaries**:
   - Update endpoints live under `/api/admin/system/...` (`GET /api/admin/system/update-status`, `POST /api/admin/system/upgrade`, `GET /api/admin/system/upgrade`), accessible **only to interactive `admin` sessions** (hidden from regular members and permanently blocked for MCP credentials);
   - Triggering one-click upgrades requires prebuilt image mode with `PIES_AUTO_UPGRADE_ENABLED=true`; source development deployments display read-only version info with upgrade actions disabled;
   - **Offline tolerance**: Unreachable registries degrade silently to "check unavailable" without surfacing errors or blocking modeling/solving workflows.
2. **Version Detection & Frontend Flow**:
   - The backend caches registry checks (default 12 h, with manual refresh support) by querying OCI Labels on `pies-backend:latest` from the active registry and comparing against local `iesplan.__version__`;
   - When a newer version is available, administrators see a non-blocking update banner at the top bar (dismissible per target version) that navigates directly to **Settings → System Version & Updates**;
   - The panel shows current/latest versions, build timestamp, external changelog links (Gitee for China mirror / GitHub for global), and registry source selection (TCR / ACR / GHCR / Docker Hub);
   - **Pre-upgrade gates**: Upgrades are blocked while computation tasks are running (`active_tasks_count > 0`); if the target image's `fun.maopao.pies.compose-schema` exceeds local `PIES_COMPOSE_SCHEMA_VERSION`, the UI refuses to overwrite `docker-compose.yml` and presents terminal upgrade instructions instead.
3. **Ephemeral Standalone `pies-updater` Container (Avoiding Self-Termination)**:
   - `backend` still never mounts `/var/run/docker.sock`; upon admin confirmation, `backend` calls `job_runner`'s controlled `POST /v1/system/upgrade`;
   - Scoped strictly to the declared host deploy directory (`PIES_JOB_RUNNER_HOST_DEPLOY_DIR`), `job_runner` reuses the `pies-job-runner` image (bundled with static `docker` CLI + `compose` plugin and controlled updater entry point—no fifth first-party image) to launch an **ephemeral standalone `pies-updater` container outside Compose lifecycle management**, persisting live progress to `/data/system/upgrade-status.json`:
     - `pulling`: Pre-pulls target images while the app remains online (falling back to the backup registry on error; aborts cleanly with zero disruption if pull fails);
     - `backing_up`: Tags current app and ready plugin images as `pies-rollback-*`, briefly pauses `web` + `backend`, and creates a standard `ies.ops-backup@1.0.0` snapshot;
     - `switching`: Atomically updates `PIES_VERSION` (and selected registry prefix) in `.env` and runs `docker compose up -d`;
     - `verifying`: Waits for the new `backend` `/api/readyz` (covering forward migrations and official-suite convergence)—marks `succeeded` and exits on pass, or **automatically rolls back** (restoring old `.env`, `pies-rollback-*` tags, single-transaction DB restore, atomic `/data/objects` swap, and restarting the previous stack) and records `rolled_back` with diagnostics on failure.
   - During the brief container restart window (~15–30 s), the frontend tolerates transient `502`/disconnects while polling until the stack returns healthy, then displays the result plus backup archive path and prompts a one-click page reload.

### Forward-Only Migrations, Downgrade Guards & Official Suite Convergence

- **Release-segment forward migrations & downgrade guard**:
  - Database upgrades are managed by the lightweight idempotent release-segment runner (`iesplan.migrations` + `schema_migrations` table), anchored at the `2.0.0` public baseline and executing each public release segment sequentially across multi-hop upgrades (fresh empty databases create current tables directly and stamp the active baseline watermark) without maintaining fragile database `downgrade` code; supports read-only `python -m iesplan.migrations --precheck` (guards, in-flight task drain, and affected-draft notices), `--apply`, and `--print-min-upgrade-from`.
  - Starting older code against a newer migrated database fails fast with `FutureMigrationError`, instructing operators to restore a matching snapshot via `pies-ops rollback` / `restore`; upgrading directly from a database older than the minimum supported baseline fails fast with `UnsupportedUpgradePathError`.
- **Incremental official-suite convergence on restart**: `bootstrap_official_suite()` compares declared `/app/official-suite/manifest.json` metadata (`version`/`revision` and `compatibility.pies`) at startup—skipping per-artifact installation and plugin builds when unchanged, and incrementally installing newly added official artifacts or upgrading/refreshing changed active `offline_import` items without ever resurrecting admin-disabled artifacts or overriding per-user enablement preferences.
- **Upgrade and recovery drills**: Recovery drills MUST verify representative projects, task snapshots, and sealed results through normal public read APIs (`GET /api/projects`, task results, and `/api/admin/health`) rather than patching raw disk paths.
