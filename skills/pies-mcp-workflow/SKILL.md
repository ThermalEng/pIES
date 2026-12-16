---
name: pies-mcp-workflow
description: Operational workflow methodology for collaborating with pIES via its stateless Streamable HTTP MCP server (/api/mcp). Covers live contract discovery, integrated energy system modeling order, non-standard Excel-to-step-CSV cleaning, authorized compute submission with mandatory evaluation confirmation, and contract-first device model / zero-SDK algorithm plugin authoring.
---

# pIES MCP Engineering Workflow Guide

> **Single-Source Rule**: This skill provides operational methodology, checklists, and minimal workflow examples only. Never rely on memorized schemas, parameter dictionaries, or endpoint layouts. Always fetch authoritative schemas, platform semantics, enabled devices, and available plugins live from `/api/mcp`.

## 1. Live Discovery First (Always Start Here)

Before creating models, datasets, configurations, or extensions, query the live instance:

1. **Platform semantics & docs**: `get_platform_semantics`, `list_help_docs`, `get_help_doc`, `list_finance_profiles`, `get_finance_profile`.
2. **Authoritative schemas**: `list_public_contracts`, `get_public_contract` (or read `pies://contracts/<filename>` resources).
3. **Active user catalog**: `list_enabled_devices` (port names, carriers, units, sign conventions) and `list_available_plugins` (exact `plugin@version` refs, capabilities, and `parameters_schema`).

## 2. Integrated Energy System Modeling Order

Follow this sequence when building or modifying a project via MCP:

1. **Create, list, or clone project**: `create_project` (confirm `currency`, `baseline_resolution`, `baseline_start_year`, `baseline_operation_years`) or `clone_project`. Discover and inspect existing projects with `list_projects` and `get_project` (archive lifecycle: `archive_project`, `unarchive_project`).
2. **Prepare datasets (upload or Data Generators)**:
   - Inspect existing project datasets via `list_project_datasets`.
   - Clean local spreadsheets into canonical `ies.device-data` or `ies.price-series` step CSV files using [`references/excel-cleaning-checklist.md`](references/excel-cleaning-checklist.md).
   - Call `create_dataset` then `upload_dataset_version` with inline `csv_text` or `csv_base64` (never pass local filesystem paths) and a concise verbatim `conversion_note`.
   - Or insert declarative `data_generator` recipes via `create_dataset(..., generator_recipe=...)` / `update_dataset_generator_recipe`, then call `regenerate_project_datasets` and poll `get_dataset_regeneration_status` to materialize immutable versions in DAG topological order (`delete_dataset` removes unreferenced datasets).
   - Call `get_dataset_profile` (with optional `column`, `window`, and `start`) to verify integral energy, peaks, calendar anchors, native-resolution representative windows, and quality hints before binding.
3. **Author topology & device economics**:
   - Inspect enabled device prototypes via `list_enabled_devices` (filterable by `category`, `tier`, `carrier`, `has_economics`, `tag`, `in_palette`, `pinned`, `q`; toggle member library flags with `set_artifact_preferences`).
   - Apply ordered semantic commands via `update_project_draft`:
     - Clone a library prototype as a self-contained project node with `model.clone_prototype` (auto-imports resolution-matched seed CSVs and returns `unbound_notices` on mismatches), duplicate an existing node with `model.duplicate_device`, or write/modify self-contained inline nodes (`asset_origin`, `properties`, `interfaces`, `equations`, `predefined_interfaces` with optional `column`, `economics`, `extensions`) via `model.upsert_device`.
     - Connect ports with `model.upsert_connection` and declare system blocks with `assembly.set_system_equations`.
   - Author device-bound `economics` directly inside the device node: `existing` devices take `energy_tariffs` (`constant` / `time_series` / `monthly_daily` / `monthly_tiered` pricing and optional `max_capacity_charge`); `new` devices take `construction[]` and `maintenance[]` (`annual_constant` / `annual_series` / `interface_flow`).
   - Node edits stay local to the project; call `save_device_to_library` only when you explicitly want to promote a project node into your reusable user device library (`user.<public_namespace>.device.<slug>`).
4. **Configure regional finance, planning, and calculation**:
   - Bind or inspect a regional generic `FinanceProfile` (`set_project_finance_profile`, `get_project_finance_profile`, or `register_finance_profile`), manage project-level `FinanceOverrides` (`save_project_finance_overrides`, `get_project_finance_overrides`, `clear_project_finance_overrides`), and inspect merged `EffectiveFinanceConfig` via `get_project_effective_finance`.
   - Read or save planning and calculation configs (`get_project_planning_config`, `save_project_planning_config`, `get_project_calculation_config`, `save_project_calculation_config`) using exact `plugin@version` refs from `list_available_plugins`.
   - Snapshot or roll back working state with `create_project_version` / `restore_project_version`.
5. **Validate until zero blocking diagnostics**:
   - Call `validate_project` and fix every blocking diagnostic before any calculation.
6. **Compute & decision loop (requires `allow_task_submission=true`)**:
   - Confirm with the engineer all mandatory top-level `evaluation` inputs (`evaluation_years`, `construction_period`, `operation_years` matching `project_baseline.operation_years`, `discount_rate`, `construction_payments`, optional `comparison`). Do not pass retired `maintenance_expenses` in `evaluation` (maintenance belongs in `new` devices' `economics.maintenance[]`), and never fabricate engineering-economic assumptions silently.
   - Submit with `submit_task` (pinning the saved `config_revision`), browse and monitor with `list_project_tasks` and `get_task_detail`, inspect frozen snapshot inputs via `get_task_inputs`, and inspect sealed outputs (`solver_summary`, `financial_evaluation`, `evaluator_results`, `evaluation_reports`) via `get_task_result` and paginated `get_task_result_series`.
   - Derive follow-up scenarios with `apply_task_result` (allowed on default credentials).
   - Use `cancel_task`, `retry_task`, `retry_task_evaluator`, and `select_task_result` (`adopt` / `reference`) only when authorized and requested.

## 3. Credential Scope & Payload Boundaries

- **Default MCP credentials**: Full read/discovery, project/draft/config/version authoring, payload dataset upload, validation, `apply_task_result`, and artifact validation/local-catalog import.
- **Compute-authorized credentials (`allow_task_submission=true`)**: Additionally enable `submit_task`, `cancel_task`, `retry_task`, `retry_task_evaluator`, and `select_task_result`.
- **Never exposed via MCP**: Project deletion, `/admin` governance/approvals, password changes, and MCP credential management. MCP tokens are rejected on general REST routes.
- **Pure payload exchange**: Always transmit CSVs, `.device.yaml`, and plugin packages via text, relative `files` map, or Base64 payload; never pass host or server filesystem paths.

## 4. Reference Checklists

- Non-standard Excel cleaning & `conversion_note` guidelines: [`references/excel-cleaning-checklist.md`](references/excel-cleaning-checklist.md)
- Device model & zero-SDK algorithm plugin authoring workflow: [`references/artifact-authoring-examples.md`](references/artifact-authoring-examples.md)
