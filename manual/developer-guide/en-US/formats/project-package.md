# Project Package

> Contract ID: `ies.project-package`; Target `format_version`: `"1.0.0"` (`1.10.0` Effective Target Contract); File Format: `*.zip` (containing root `manifest.json`)

Project Package is the offline portability and archive format for a project. It includes project metadata (with the four-field immutable `project_baseline`: `resolution`, `start_year`, `operation_years`, `scenario_mode`), the active working state (with inline self-contained device nodes), historical versions, finance and planning configs, the current calculation config, dataset and price-series versions (including optional `generator_recipe` definitions and their transitive upstream dataset closure), and historical result evidence. It excludes accounts, passwords, sessions, permissions, and host paths. Source database IDs serve as package-internal lookup keys and receive fresh identities on confirmed import.

## ZIP Directory Layout

```text
manifest.json
project.json
draft.json                      # Active draft (all device nodes are Copy-on-Drop self-contained definitions)
finance_profile.yaml            # Active working state FinanceProfile
finance_overrides.yaml          # Active working state FinanceOverrides (empty overrides doc if none)
effective_finance.yaml          # Active working state Effective snapshot (verified by re-merging sources)
planning_config.yaml            # Active working state planning config (absent if unset)
calculation_config.json        # Current saved calculation configuration, when present
versions/0001.json …            # Packaged historical version snapshots (device nodes also inline & self-contained)
datasets/{dataset_id}/v{version_no}/dataset.json    # Dataset / price-series version metadata
datasets/{dataset_id}/v{version_no}/{file_kind}.csv # Corresponding dataset or price-series CSV
evidence/{package_id}.json …    # Historical result evidence (preserves provenance; does not fabricate local tasks)
version_configs/{NNNN}/*.yaml   # Per-historical-version independent finance & planning dependency files
```

*(Note: Starting in `1.9.0`, every device node inside the project draft and historical versions inlines `properties`, `interfaces`, `equations`, `asset_origin`, `predefined_interfaces`, and `economics` directly, retiring legacy `models/*.json` and `manifest.files.models` per-project model catalogs.)*

## Key Structure of `manifest.json`

Top-level `manifest.json` contains `format_version`, `package_type: "project"`, `objects: [{path, size_bytes, media_type}]`, and `files: {project, draft, configs, versions[], datasets[], evidence[], version_configs}`. Every path MUST correspond 1-to-1 with `objects` and actual archive entries with exact byte sizes, rejecting duplicate paths, unknown fields (including retired `files.models`), or out-of-bounds paths.

```json
{
  "format_version": "1.0.0",
  "package_type": "project",
  "objects": [
    {"path": "project.json", "size_bytes": 412, "media_type": "application/json"},
    {"path": "draft.json", "size_bytes": 1840, "media_type": "application/json"},
    {"path": "finance_profile.yaml", "size_bytes": 190, "media_type": "application/yaml"},
    {"path": "finance_overrides.yaml", "size_bytes": 96, "media_type": "application/yaml"},
    {"path": "effective_finance.yaml", "size_bytes": 280, "media_type": "application/yaml"},
    {"path": "versions/0001.json", "size_bytes": 1820, "media_type": "application/json"},
    {"path": "datasets/7/v2/dataset.json", "size_bytes": 388, "media_type": "application/json"},
    {"path": "datasets/7/v2/data.csv", "size_bytes": 1024, "media_type": "text/csv"},
    {"path": "version_configs/0001/finance_profile.yaml", "size_bytes": 190, "media_type": "application/yaml"},
    {"path": "version_configs/0001/finance_overrides.yaml", "size_bytes": 96, "media_type": "application/yaml"}
  ],
  "files": {
    "project": "project.json",
    "draft": "draft.json",
    "configs": {
      "finance_profile": "finance_profile.yaml",
      "finance_overrides": "finance_overrides.yaml",
      "effective_finance": "effective_finance.yaml"
    },
    "versions": ["versions/0001.json"],
    "datasets": ["datasets/7/v2/dataset.json"],
    "evidence": [],
    "version_configs": {
      "0001": {
        "finance_profile": "version_configs/0001/finance_profile.yaml",
        "finance_overrides": "version_configs/0001/finance_overrides.yaml"
      }
    }
  }
}
```

### `files.version_configs`

Every historical version `versions/NNNN.json` carrying `effective_finance` or `planning_config` references MUST carry its exact dependency YAML files under `files.version_configs["NNNN"]` (`finance_profile`, `finance_overrides`, `effective_finance`, `planning_config`, omitting keys only when absent). On import, the finance snapshot MUST be re-merged and verified from the packaged raw `FinanceProfile` and `FinanceOverrides` (rejecting imports if a Profile with the same ID already exists in the target DB with conflicting content)—never substituting current config or the target DB's latest Profile for historical version dependencies.

### Dataset, Data-Generator Recipe Closure, and Price-Series Reference Integrity

- Exporting a project package requires that no project data-generator dataset is unmaterialized (`0` versions) or pending regeneration, ensuring every exported archive carries complete materialized canonical CSVs.
- Every dataset version and price-series object referenced by device-node `predefined_interfaces` or `economics.energy_tariffs` (`time_series` and `monthly_daily`) across the active draft, historical versions, and evidence snapshots—**together with both transitive upstream closures**: (1) the latest materialized version of each included active generator dataset together with the latest versions of all upstream datasets transitively referenced by its active `generator_recipe` (including `data_raw` reference series and intermediate generator datasets not bound directly on the canvas, ensuring imported generators remain immediately up-to-date and solvable even when the active draft binds a historical version), and (2) the **exact historical `dataset_version_id`s** transitively referenced by any exported materialized version's `provenance.generator_generation.upstream_versions` (for example, when a historical version binds `B@1` generated from superseded `A@1`, `A@1` travels in the closure too)—MUST be carried completely under `files.datasets` (with `dataset.json` preserving self-describing `generator_recipe: {plugin_ref, parameters, seed, reference_paths, declared_output}` so upload validation and remapping locate all column-reference paths deterministically via `reference_paths` without inspecting plugin manifests or conflating similarly shaped ordinary parameters, alongside each version's `provenance.generator_generation` and CSV payload; all closure members count as valid references rather than orphan rejections, whereas missing any direct or transitive version, dangling recipe references, or entries outside the closure are rejected explicitly at upload validation, never silently skipped or left dangling).
- Confirmed import reconstructs datasets, versions, object-storage records, and `generator_recipe` definitions in topological dependency order in the target database, remapping 1-to-1 to fresh target identities across drafts, historical versions, `generator_recipe.parameters` (via `generator_recipe.reference_paths`), and each materialized version's own `provenance.generator_generation` (`parameters` via that version snapshot's own `reference_paths` and `upstream_versions` keys/values mapped to the exact target `dataset_id` / `dataset_version_id`), ensuring pure-function staleness checks immediately recognize imported datasets as up-to-date and preserve exact lineage for both historical and current versions without requiring regeneration.

### Current Calculation Configuration and Plugin Dependencies (Zero Device-Library or Data-Generator Lock)

- `files.configs.calculation_config` may point to `calculation_config.json`, whose body follows the 12-field `ies.calculation-config@1.0.0` contract. Confirmation creates the first calculation config revision for the new project; packages omitting this file leave calculation config unset.
- **Self-contained device nodes require zero global device-library pre-installation**: Because all physical equations, ports, and economic parameters of project device nodes travel inline inside `draft.json` and `versions/NNNN.json` (`source_prototype` is read-only provenance only), **importing a project package never requires installing or enabling any global Device Library prototypes on the destination instance**.
- **Solving and evaluation plugin check (no data-generator pre-install lock)**: Upload validation checks only the exact solving and evaluation plugin versions (`ID@version` for `generator` / `solver` / `evaluator` / `algorithm`) explicitly selected in `calculation_config.json`. When required solving/evaluation plugins are not installed and enabled for the importing member, `params.reasons` lists the missing plugin `ID@version` entries and directs the user to "Models & Algorithms" before retrying; because materialized CSVs of generated datasets travel inside the package, **importing a project package to inspect curves or submit optimization solves never requires pre-installing `data_generator` plugins** (`data_generator` `ID@version` availability is verified only when editing a `generator_recipe` or triggering unified project dataset regeneration); plugin references appearing solely inside historical result evidence require no installation.

## Two-Phase Import Semantics

1. **Upload and proposal**: Validates archive integrity, Manifest structure, self-contained device-node structures and equation contracts, dataset/price reference closure, finance merge consistency, and computation plugin availability, returning full diagnostics via `params.reasons` on failure; passing creates a staged proposal without creating a project.
2. **Confirm and publish**: Within a single database transaction, creates the target project and reconstructs config revisions, dataset/price-series versions, and draft/historical-version reference mappings; failure at any step rolls back the entire transaction cleanly without creating partial projects, leaving an accepted proposal retryable.
