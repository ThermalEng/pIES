# Models and Algorithms Extension Guide

> Status: Effective Specification; Product Version: `2.0.0`; Governing Spec: Architecture Constitution; Related Formats: [Device Model YAML and Prototype Package](formats/device-model-yaml.md), [Algorithm Plugin Package](formats/algorithm-plugin-package.md), [Calculation Config](formats/calculation-config.md)

This guide defines the long-term delivery standards, public market index and stateless submission contracts, identity and single-active-version model, orthogonal operating mode and approval controls, and security isolation boundaries for self-contained device prototypes (`.device.yaml` / `.device.zip`), layered Device Library management, algorithm plugin packages, and the independent public **pIES Market**.

## Core Architectural Positioning

The models and algorithms ecosystem comprises **local management (`ThermalEng/pIES`)** and an **independent public marketplace (`ThermalEng/pIES-Market`)**:

- **Local device prototype library & plugin management**: Manages layered self-contained engineering device prototypes (`ies.device-model`, unified across bidirectional forms for identity/classification/`properties`/`interfaces`/`regional_economics`, online YAML editing, and both standalone `.device.yaml` and `.device.zip` prototype package import/export; Form view displays dynamic order-based numbers for construction/maintenance items and `equations.relations[]` while preserving all existing internal IDs verbatim and assigning unique IDs only to newly added entries, with cursor-position symbol insertion for device equations) and algorithm plugins (`ies.algorithm-plugin` ZIPs built under controlled isolation, offline self-tested, and executed along the single-chain container pipeline). All public `.schema.json` contracts reside in single-source `contracts/schemas/`, and plugins execute as zero-SDK, language-agnostic command-line processes.
- **pIES Market (public marketplace)**: Decoupled from any pIES deployment instance, composed of a static JSON index (`index.json`), artifact distribution with a co-hosted pure static browse/download page (allowing unauthenticated filtering, engineering selection spec/README/license/`sha256` inspection, and offline `.device.zip` or `.algorithm.zip` downloads), and an independent self-hostable thin stateless submission gateway. The public market MUST NOT become a runtime dependency for local pIES computation—when the market is disabled, unreachable, or offline, locally installed device prototypes, plugins, and offline import/export continue operating normally.
- **Public contracts** live in the pIES `contracts/` package. The standalone Market pins a full pIES commit SHA in `contracts.ref`. PR checks and static builds mount that revision’s contracts read-only. Update the pin to adopt a new revision. The static site and offline installations require no source repository access at runtime.
- **Separated "Device Models vs. Algorithm Plugins" views in `/custom` & admin console split**: The unified `/custom` ("Models & Algorithms") entry separates **engineering device prototype selection** from **software algorithm plugins** according to their distinct workflows:
  - **"Market & Installed"** (with URL-backed **"Device Models"** and **"Algorithm Plugins"** sub-views):
    - **Device Models sub-view (Engineering Selection & Device Library Center)**: Uses an engineering equipment selection card grid displaying schematic figures (`assets/*`), input→output port flows and carriers, required external `predefined` data slots, key default parameters, and per-region `regional_economics` summaries; supports filtering by 6 functional categories (`category`), specificity tier (`tier`: `generic` / `specialized`), energy carriers (`carriers`), presence of economics, freeform `tags`, and installation state, plus per-member **star/pin (`pinned`)** and **canvas quick-palette resident (`in_palette`)** toggles on installed prototypes; the Level-2 detail page (`/custom/artifacts/device_model/:artifactId`) renders bilingual `README` / `CHANGELOG`, figure galleries, and full port/equation/regional-economics tables;
    - **Algorithm Plugins sub-view**: Focused on the five software plugin kinds (`data_generator` Data Generator / `generator` Solver Bundle Generator / `solver` Solver / `evaluator` Evaluator / `algorithm` Unified Algorithm), highlighting semantic version, `consumes` / `produces` contract badges, generator/solver mathematical capability declarations (`math_model`), evaluator static `indicators` summaries, license, `sha256`, and Level-2 README/CHANGELOG/math-model/parameter-schema/reference-preset details;
    - Both sub-views mark each entry with one of three primary badges: **`Remote`** (visible in Online mode only), **`Local (Not Installed)`** (local catalog `ready` but not installed by the current member), or **`Local (Installed)`** (installed into the current member's Device Library or plugin catalog).
  - **"My Creations / Drafts"**: Hosts the personal self-contained device prototype editor (form/YAML/file import-export, draft saving, library publication, and specialized prototypes saved from project canvases via "Save to Device Library") alongside local submission records and backend lifecycle states (`pending_approval` / `building` / `ready` / `build_failed` / `disabled`) with diagnostics.
  - **Admin Console (`/admin`)**: Centralizes the two orthogonal instance policies (`market_mode` and `local_upload_requires_approval`), market index and submission gateway URLs, optional `pip_index_url` mirror/intranet source, pending approval queue, and enabling/disabling/uninstalling local catalog entries.

## Identity, Namespace Ownership, and Single Active Version Model

### Stable Namespace and Ownership Rules

| Source Category | Stable Identifier Format | Ownership, Market Conversion, and Version Rules |
|---|---|---|
| Official Market releases | `ies.<type>.<slug>` | Reserved for official maintenance and official publications; each `(kind, stable_id)` keeps only 1 current active version or publication `revision` in the local catalog |
| Single-instance local personal drafts | `user.<public_namespace>.<type>.<slug>` | `public_namespace` is a system-allocated 12-char Base32 CSPRNG token (60-bit entropy), immutable for life, preventing cross-instance offline package collisions and redacting internal usernames |
| Community / vendor public market | `<publisher>.<type>.<slug>` | Public market submissions converge to a readable `<publisher>` prefix; upon first approved PR, `publishers.yaml` binds `<publisher>` to the verified public maintainer email (consented before OTP), restricting subsequent submissions and PR updates to the live email recorded on `main`; official `ies` MAY optionally register a public contact email in `publishers.yaml` while external gateway submissions to `ies.*` remain forbidden |

- **Preserving original identity and revision across instances**: Downloading from the public market or importing an offline package **preserves the original stable ID and publisher-assigned exact version or integer `revision` verbatim** (`.device.yaml` bodies embed no version field; `revision` travels in packaged `meta.yaml`, market index metadata, or import parameters, defaulting to `revision = 1` for bare `.device.yaml` or local `.device.zip` imports omitting `meta.yaml`), never renumbering locally.
- **Conflict rejection and explicit overwrite upgrade**: The local catalog keeps **only 1 current active version** per `(kind, stable_id)`: duplicate submissions for the same `(kind, stable_id, version/revision)` are rejected directly with `409` conflict (**automatic renaming, auto-incrementing revisions, or silent overwrites are strictly prohibited**); submitting a new version or `revision` for the same `(kind, stable_id)` performs an explicit **overwrite upgrade**—replacing the active catalog entry in place and deleting any old plugin image on a best-effort basis (logging a warning on cleanup failure without affecting the new version). **The platform provides no multi-version coexistence**: for **device prototypes**, existing project nodes are already Copy-on-Drop inlined (assembly and solving never query the Device Library), so catalog overwrite upgrades affect only subsequent drops without breaking or mutating existing projects; for **algorithm plugins**, both `CalculationConfig` and dataset `generator_recipe` entries pin exact semantic `version` references: after an overwrite upgrade, already-materialized `DatasetVersion` CSVs and sealed immutable snapshots/results remain intact, while editable plugin instances follow the three-entry upgrade lifecycle in [Public Contract Compatibility and Data Migration Policy](compatibility-and-migration.md#52-plugin--project-instance-three-entry-upgrade-lifecycle) (official upgrades migrate all projects, entering a project prompts/reports compatibility, importing a project auto-upgrades official plugins and prompts sequentially for non-official plugins, with optional container-isolated `migration` scripts in `plugin.yaml`).

### Instance-Level Single-Version Cache and Snapshot Freezing

- **No runtime hot-reloading**: Web, API, and scheduler control-plane processes never load or `import` user plugin source code; the composition root statically registers trusted execution bridges at startup only.
- **Instance-level single active version cache + per-member installation**: Underlying artifact blobs and built plugin images maintain one unique current active version per `(kind, stable_id)` in the instance catalog, while installation/activation state is tracked independently **per member**. Consumption differs strictly by artifact class: **device prototypes** are read from the member's installed catalog solely during library browsing, palette rendering, and Copy-on-Drop cloning (`id` and `revision` record only non-semantic read-only `source_prototype` provenance on the newly cloned node, creating zero runtime reference from the project back to the catalog), whereas **algorithm plugins** are referenced by exact `(stable_id, version)` inside dataset `generator_recipe` records (Data Management phase) or `CalculationConfig` (task-solving phase) without multi-version coexistence (editable instance migration on plugin upgrade follows [Public Contract Compatibility and Data Migration Policy](compatibility-and-migration.md#52-plugin--project-instance-three-entry-upgrade-lifecycle)).
- **Immediate post-install availability, zero project lock on device prototypes & submission freezing**: Only active `ready` artifacts installed by the current member MAY be selected from the Device Library palette, data-generator recipes, or calculation configs (drafts and unready entries are prohibited). **Coupling rules differ strictly across device prototypes, data generators, and solving/evaluation plugins**: dropping a device prototype onto a canvas performs Copy-on-Drop into a self-contained project node, so subsequent upgrades, disables, or uninstalls of device prototypes **never affect existing project drafts, historical versions, or in-flight tasks**; series emitted by `data_generator` plugins materialize as immutable `DatasetVersion` CSVs, so upgrading, disabling, or uninstalling a data generator never disrupts curve previews, bindings, or subsequent optimization tasks (requiring exact-version availability solely when editing a recipe or triggering unified project dataset regeneration); solving and evaluation plugins are referenced by exact version in calculation configs and freeze into `CalcSnapshot` at submission, using a direct-operation model for upgrades/disables/uninstalls (missing plugin images fail affected unstarted stages explicitly while frozen inputs and persisted evidence remain intact).

### External Integrity Verification Boundary

In strict compliance with the Architecture Constitution's "validate only at true boundaries" principle, only **public market remote downloads** verify the `sha256` declared in `index.json` alongside archive safety and contract validation once prior to ingestion; local uploads and offline imports do not require or check `expected_sha256`.

Once ingested into managed object storage under an immutable `ObjectId`, pIES database tables, snapshots, and runtime handoffs **never store, recompute, or compare SHA-256 digests**, nor use content digests as business identifiers.

## Public Market Index Contract and Stateless Submission Protocol

### Static Market Index Contract (`ies.market-index@1.0.0`)

`index.json` generated by `ThermalEng/pIES-Market` is the **sole authoritative public artifact catalog** consumed identically by both the co-hosted static browse/download web page and pIES clients (no duplicate catalog is maintained):

```json
{
  "schema": "ies.market-index",
  "schema_version": "1.0.0",
  "generated_at": "2026-12-12T12:00:00Z",
  "artifacts": [
    {
      "id": "acme.device.chp",
      "kind": "device_model",
      "revision": 2,
      "name": { "zh_cn": "燃气热电联产机组", "en_us": "Gas CHP Unit" },
      "description": "Self-contained gas CHP prototype with region-keyed default capex and O&M presets.",
      "publisher": "acme",
      "maintainer_email": "maintainer@acme.example",
      "license": "MPL-2.0",
      "compatibility": { "pies": ">=2.0.0,<3.0.0" },
      "url": "artifacts/acme.device.chp-r2.device.zip",
      "readme_url": "artifacts/acme.device.chp-r2.README.md",
      "device_summary": {
        "category": "conversion",
        "tier": "generic",
        "tags": ["chp", "cogeneration"],
        "asset_origin": "new",
        "carriers": ["electricity", "gas", "heat"],
        "ports": [
          { "id": "gas_in", "type": "in", "carrier": "gas", "unit": "kW", "label": { "zh_cn": "燃气输入", "en_us": "Gas Input" } },
          { "id": "electricity_out", "type": "out", "carrier": "electricity", "unit": "kW", "label": { "zh_cn": "发电输出", "en_us": "Electricity Output" } },
          { "id": "heat_out", "type": "out", "carrier": "heat", "unit": "kW", "label": { "zh_cn": "供热输出", "en_us": "Heat Output" } }
        ],
        "key_properties": [
          { "id": "rated_electric_kw", "value": 1000, "unit": "kW", "label": { "zh_cn": "额定电功率", "en_us": "Rated Electric Power" } },
          { "id": "electric_efficiency", "value": 0.38, "unit": "1", "label": { "zh_cn": "发电效率", "en_us": "Electric Efficiency" } }
        ],
        "has_economics": true,
        "supported_regions": ["CN-Mainland"],
        "regional_economics_summary": {
          "CN-Mainland": {
            "price_basis": "tax_exclusive",
            "currency": "CNY",
            "construction": [
              { "id": "equipment", "linear": [{ "property": "rated_electric_kw", "unit_cost": { "value": "4500", "unit": "CNY/kW" } }] }
            ],
            "maintenance": [
              { "id": "routine_om", "kind": "annual_constant", "property": "rated_electric_kw", "unit_cost": { "value": "120", "unit": "CNY/kW/a" } }
            ],
            "energy_tariffs": []
          }
        }
      },
      "sha256": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
      "size_bytes": 28672
    },
    {
      "id": "acme.solver.cbc_mps",
      "kind": "solver",
      "version": "1.0.0",
      "name": { "zh_cn": "CBC MPS 求解器", "en_us": "CBC MPS Solver" },
      "description": "Consumes standard MPS bundles and emits solver-neutral primal solutions.",
      "publisher": "acme",
      "maintainer_email": "maintainer@acme.example",
      "license": "MPL-2.0",
      "compatibility": { "pies": ">=2.0.0,<3.0.0" },
      "consumes": ["ies.solver-bundle.mps@1.0.0"],
      "produces": ["ies.primal-solution@1.0.0"],
      "math_model": {
        "supported_problem_types": ["lp", "milp"],
        "supported_capabilities": ["linear_objective", "linear_constraints", "integer_vars", "binary_vars"]
      },
      "url": "artifacts/acme.solver.cbc_mps-1.0.0.algorithm.zip",
      "readme_url": "artifacts/acme.solver.cbc_mps-1.0.0.README.md",
      "sha256": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
      "size_bytes": 102400
    }
  ]
}
```

- **Version markers & atomic `.device.zip` packaging**: Without adding a parallel artifact `kind`, device prototypes keep `kind: "device_model"` and positive integer `revision`; index builds package the entire device directory into `artifacts/<id>-r<revision>.device.zip` (`sha256` and `size_bytes` cover the whole ZIP so model, regional economics, documentation, and figures stay atomically consistent) and extract a read-only `device_summary` projection from packaged `.device.yaml` so uninstalled remote items render complete engineering selection cards without pre-downloading archives (requiring zero extra manual summary fields in `.device.yaml`):
  - `key_properties` projects up to the first 6 declared entries of `.device.yaml` `properties` in declaration order;
  - `ports[]` and `key_properties[]` automatically project optional `label` from each item's `engineering_semantics.label` (UI falls back to the ID when omitted);
  - `supported_regions` and `regional_economics_summary` (`null` or omitted when `regional_economics` is empty) project display-ready per-region selection cost summaries: `price_basis`, unified `currency`, `construction[]` (`{id, fixed?, linear?}`), `maintenance[]` (`annual_constant` / `annual_series` with `schedule_count` / `interface_flow`), and `energy_tariffs[]` (`{interface, direction, pricing_kind, value?, has_max_capacity_charge}`). The five algorithm plugin kinds continue using three-part semantic `version` and `.algorithm.zip`; when a `kind: evaluator` plugin declares static `indicators` in `plugin.yaml`, `build_index` automatically projects optional `indicators[]` (`{id, label: {zh_cn?, en_us?}, unit}`) onto `index.json` for uninstalled remote previews (prohibited on other plugin kinds); when a `kind: generator` or `solver` plugin declares `math_model` in `plugin.yaml`, `build_index` likewise projects optional `math_model` onto `index.json` for catalog cards and detail specs (prohibited on other plugin kinds).
- **Public maintainer email & decoupled governance**: `build_index` projects optional `maintainer_email` live from `publishers.yaml` onto each active index item (omitted when unconfigured, such as official `ies` without an email) for clickable `mailto:` links on the static market page and pIES Extensions. Publisher `status: suspended` blocks only new or modified third-party submissions without breaking full-repo builds or historical artifact downloads, while per-version delisting is controlled independently via `delisted: true` in each version's `meta.yaml`.
- **Delisting isolation**: Delisting in the public market removes or marks entries for remote distribution only and **never remotely revokes or breaks artifacts already installed on local pIES instances**.

### Thin Stateless Submission & Notification Gateway Protocol

The submission gateway requires no database or account system, treating GitHub PRs and `main` as the persistent source of truth:

1. **Public email consent & OTP request**: Contributors explicitly consent to publicly displaying their maintainer email (`public_email_consent: true`) before requesting an OTP. The gateway sends a short-lived code over SMTP (with a friendly public-contact notice) and returns a server-HMAC-signed stateless challenge token binding the normalized email and random salt (the OTP itself is HMAC-hashed, never plaintext in the token), optionally keeping a simple per-email send cooldown;
2. **Stateless verification**: Matching the code against the challenge token issues a purpose-bound, short-lived stateless submission token carrying the verified normalized email; pIES backend proxies OTP and submission requests statelessly without persisting or logging submitter emails locally;
3. **Upload pre-check, live ownership & version immutability**: Uploading `.device.zip` (the submission wizard automatically packs standalone local prototypes with `meta.yaml` into `.device.zip`) or `.algorithm.zip` with the token enforces ZIP security bounds (size/entry caps, ZipSlip/symlink/forbidden-file guards, and safe media checks) and extracts only the minimal routing envelope (deliberately omitting domain device/plugin JSON Schema, unit vocabulary, bundled CSV header, and plugin test checks so domain contract evolution never requires gateway redeployment; full contract validation is enforced by pIES clients and `pIES-Market` PR CI), verifies exact-version immutability directly against `main` (`409` if the version directory already exists on `main`, even if delisted), and checks live `publishers.yaml` on `main` for maintainer authority (enforcing a single open registration PR per unregistered namespace to prevent squatting and concurrent registration conflicts);
4. **Create PR or in-place same-version update**: When no open PR exists for `(id, version/revision)`, the gateway creates a branch and opens a PR (`201`, `updated: false`, automatically using a `-resubmit-<old_pr>` branch name if a closed unmerged PR left its branch behind); when an open PR already exists and the caller matches the live maintainer authority, the gateway appends a non-force-push commit that cleanly replaces the version directory (removing stale files) and refreshes the structured PR metadata (`200`, `updated: true`);
5. **Read-only isolated CI, Webhook email notifications & human merge**: PRs trigger a read-only `pull_request` workflow (`pull_request_target` prohibited; zero GitHub write tokens, zero SMTP/release secrets, `--network=none` during self-tests, and `--base-ref origin/main` enforcing `status: active` only on newly added or non-`delisted`-modified third-party artifacts). GitHub Webhooks (`POST /v1/webhooks/github`, verified with dedicated `GITHUB_WEBHOOK_SECRET`) trigger SMTP notifications to the live maintainer after filtering non-submission PRs, closed PRs, and stale `head_sha` runs: concise CI failure diagnostics with same-version resubmission guidance, PR merged notices, and PR closed notices with latest human reviewer feedback. After human merge, a separate trusted release workflow computes `sha256` and regenerates `index.json` and the static catalog page. **Responsibilities are explicitly bounded: the submission gateway handles only submission workflow, webhook notifications, and basic entry checks; `pIES-Market` is responsible solely for artifact structure, identity, and public contract format; publishers are responsible for public artifact content and domain correctness; and third-party code runs solely inside isolated containers.**

## Self-Contained Device Prototype Library and Layered Palette Rules

1. **Isomorphic self-contained prototypes and dual-format import/export**: Follow [Device Model YAML and Prototype Package](formats/device-model-yaml.md), carrying classification metadata (`category` / `tier` / `tags`), physical ports and equations, default `asset_origin`, constant-only `predefined_interfaces`, and region-keyed `regional_economics` (retiring `inputs` templates and bundled `data/*.csv` seed files while prohibiting embedded regional tax rates, depreciation regimes, precision, or executable code). Local uploads, offline imports, and "My Creations / Drafts" accept both standalone `.device.yaml` files and `.device.zip` packages.
2. **Layered classification and anti-clutter canvas quick palette**:
   - Per `(user_id, artifact_id)`, members track library installation (`installed`), **canvas quick-palette residency (`in_palette`)**, and **star/pin state (`pinned`)**;
   - Newly installed `tier: generic` base prototypes default to `in_palette = true` and appear in collapsible 6-category sections in the Modeling Canvas left quick palette; newly installed or canvas-saved `tier: specialized` prefab prototypes enter the member's Device Library with `in_palette = false` by default (toggleable to `in_palette = true` anytime, or draggable on demand via the canvas "+ More from Device Library…" drawer);
   - In-project parameter edits and unlocked "Advanced: Ports & Equations" tweaks remain strictly inside that project node without polluting the global Device Library unless the user explicitly runs "Save to Device Library" through the five-stage validation gate.

## Algorithm Plugin Unidirectional Pipeline, Build Trust Boundary, and Execution Rules

1. **Two-phase unidirectional execution, framework zero-copy handoffs, minimal-subprocess restoration & retryable parallel evaluators**: Following [Algorithm Plugin Package](formats/algorithm-plugin-package.md) (`plugin.yaml`) and [Calculation Config](formats/calculation-config.md), the five plugin kinds partition into two unidirectional chains—in Data Management, `data_generator` plugins run along the project dataset dependency DAG in topological order to emit immutable canonical CSV versions; in task solving, stages execute along `Frozen Input → (generator → solver → backend minimal-subprocess restoration | algorithm) → [evaluators[]: 0..N independent evaluators in parallel] → Result`:
   - **Single-in/single-out containers & framework hardlinks**: Ephemeral containers execute only single-input/single-output pluggable computation stages and never relay files manually; cross-stage read-only context is staged into `/work/in` via zero-copy hardlinks by the orchestrator;
   - **Project dataset DAG unified topological generation & single-container internal loops**: Data generators (`data_generator`) statically derive output columns and units via `output_contract` and enforce Kahn cycle checks on recipe save, executing solely via the unified asynchronous Data Management trigger in deterministic topological order with single-transaction atomic `DatasetVersion` publication (supporting joint multi-column CSV output to preserve cross-series correlations); iterative search algorithms loop internally inside one container via `iteration`;
   - **`backend` minimal-subprocess restoration & retryable parallel evaluators**: Once staged `solver` emits a 0-based original-column-order primal solution, `backend` streams `variable_map` inside a minimal `spawn` child subprocess to faithfully restore the canonical business-unit engineering solution (reclaiming memory on exit without re-solving third-party solvers; non-feasible outcomes skip solution-dependent evaluators); under feasible core solves, top-level task outcome reflects only the core solve while `0..N` independent `evaluators` run in parallel—individual evaluator failures preserve the sealed engineering solution and successful evaluation blocks, offering isolated single-evaluator retry on the results page; the official financial evaluator reuses shared `finance` rules for full forward evaluation, while third-party evaluators output self-describing `metrics` / `charts` / `tables` blocks rendered generically by the frontend; compatibility matches on `consumes` / `produces` plus optional generator/solver `math_model` three-layer checks.
2. **Build-stage trust boundary & single-index rule**:
   - Dependency-free plugins (`requirements` omitted) MUST build with `--network=none` directly atop local `pies-plugin-base`;
   - Plugins declaring `requirements.txt` build inside `job_runner`'s controlled in-memory context with **zero host business directory mounts, zero database/Redis/secret credentials, and simple timeout termination (executing builds in an isolated execution unit without probing Docker SDK private objects, underlying sockets, or response-stream internals)**; `pip_index_url` uses default public PyPI when unset and **passes solely `--index-url <pip_index_url>` when set** (never appending `--extra-index-url`, preventing multi-index non-determinism and enterprise dependency confusion while leaving upstream caching/fallback to the mirror service itself); dependency failures mark `build_failed` and surface an explicit warning naming the failed plugin/dependency and instructing the user to contact the administrator.
3. **Install-time network-disabled self-test gate & backend states**: Once built, if `plugin.yaml` declares `tests` (supporting both single-JSON shorthand and `in/` → `expected/` directory fixtures), `backend` MUST run all cases via `job_runner` in a `--network=none` container before advancing status from `building` to `ready` (marking `build_failed` on failure). **Passing self-tests proves compliance with author samples and public output structures only—the platform never endorses mathematical optimality or engineering/financial correctness**.
4. **Zero proprietary SDK & language-agnostic process contract**: The platform maintains no standalone proprietary plugin SDK; `backend` flattens and standardizes stage inputs into read-only `/work/in` (including `/work/in/parameters.json`), invokes `plugin.yaml` `runtime.entrypoint` directly with working directory `/plugin`, and authoritatively validates `/work/out` outputs against `contracts/schemas/`.

## Orthogonal Operating Modes, Approval Toggle, and Direct Uninstall

Administrators configure two **mutually orthogonal** instance policies under `/admin`:

| Admin Setting | Scope and Enforcement Rule |
|---|---|
| `market_mode` (`local` / `online`) | Controls remote `pIES-Market` connectivity: Local Mode makes zero outbound market requests, hides remote items, and disables external submissions; Online Mode enables remote browsing, downloading, and email-verified submissions |
| `local_upload_requires_approval` (`true` / `false`) | **Enforced uniformly in both Local Mode and Online Mode**: Direct downloads from the audited public market in Online Mode require no local approval, whereas **every non-admin user-supplied local upload or offline import** obeys this toggle (when enabled, static structure/contract validation places items in `pending_approval` without building images until admin approval advances them to `building → ready`; when disabled, valid uploads build and publish directly; admin imports always bypass approval). |

**Single-step disable & image cleanup**:

- When disabling or uninstalling a local artifact, administrators mark it `disabled` to immediately block new task selections and call `job_runner`'s allowlisted `delete_plugin_image` on a best-effort basis to remove the `pies.managed="true"` `pies-plugin/*` image (never touching `pies-plugin-base`; cleanup failures log warnings and clear the state reference without maintaining background retry state machines);
- **The official offline suite** includes official base device prototype packages (`.device.zip`) and core stage plugins in `market/artifacts/ies/`. The Docker build packages them into the backend image at `/app/official-suite/`. First initialization uses the standard device prototype import and plugin build and offline self-test paths. New members receive the approved, ready artifacts by default (with `generic` prototypes enabled in the canvas palette by default). Artifacts disabled by administrators remain disabled after restart.
- **To upgrade artifacts on an existing instance**, first upgrade pIES, then select the new release in Market or import it from the bundled offline suite in local mode. Calculation configurations reference exact plugin versions. Select the new version and save the configuration after replacing a plugin.
- The generator and financial evaluator share pure mathematical rules in `market/official_shared/`. The packer injects the modules listed in `official_inject.yaml`. The `pies_market.export_official` command exports self-contained artifacts to the standalone Market repository.
- **Object reference protection**: Object-storage packages referenced by historical project versions, task snapshots, or evidence remain protected by reference manifests (`object_refs`) and MUST NOT be physically deleted.

## External Delivery Self-Check List

- **Before submitting a device prototype**: Confirm `1.0.0` schema and five-stage validation compliance, accurate `category` / `tier`, use of `regional_economics` and `constant`-only `predefined_interfaces`, absence of regional tax rates/precision/code fields and `data/*.csv` files, and readable `<publisher>` prefix, `meta.yaml`, and explicit license for market submissions.
- **Before submitting an algorithm plugin**: Confirm `plugin.yaml` sits directly at the ZIP root (declaring a valid `runtime.entrypoint` command array, `compatibility.pies` version constraint, and matching `consumes`/`produces` contracts) and passes `--network=none` self-tests via local upload or `pies_market.check_pr --docker-selftest`; include a clear `README.md`, explicit license, and at least one network-free `tests` case for public market submissions.
- **MCP-assisted development and local import**: Public contract lookups and stateless static validations never mutate the active local catalog; formal local-catalog imports invoke the standard import/upload use cases independently, inheriting `local_upload_requires_approval`, single-active-version rules, and `--network=none` self-test gates verbatim (see [MCP Collaboration Adapter](mcp.md)).
