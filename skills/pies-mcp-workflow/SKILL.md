---
name: pies-mcp-workflow
description: Operational workflow methodology for collaborating with pIES via its stateless Streamable HTTP MCP server (/api/mcp). Covers summary-first live discovery, guide resources and 8 built-in prompts, integrated energy system modeling order, non-standard Excel-to-step-CSV cleaning, 3-channel diagnostic self-correction, authorized compute submission with mandatory evaluation confirmation, and contract-first device model / zero-SDK algorithm plugin authoring.
---

# pIES MCP Engineering Workflow Guide

> **Single-Source Rule**: This skill provides operational methodology, checklists, and minimal workflow examples only. Never rely on memorized schemas, parameter dictionaries, or endpoint layouts. Always fetch authoritative schemas, platform semantics, draft command specs, enabled devices, and available plugins live from `/api/mcp`.

## 1. Summary-First Live Discovery (Always Start Here)

Before creating models, datasets, configurations, or extensions, query the live instance using **summary-by-default, expand-on-demand** calls:

1. **Orientation & Guides**: Read `initialize.instructions` (confirms `allow_task_submission` scope) and lightweight navigation resources `pies://guide/{start,concepts,modeling,results,extensions}`. Built-in intent prompts: `inspect_project`, `model_energy_project`, `clean_excel_to_dataset`, `configure_planning`, `review_before_submission`, `analyze_task_results`, `author_device_model`, `author_algorithm_plugin`.
2. **Platform semantics & bilingual manuals**: `get_platform_semantics` (summary index by default; narrow with `domain` / `field`), `list_help_docs`, `get_help_doc` (or `pies://manual/{locale}/{doc_id}`), `list_finance_templates`, `list_finance_profiles`, `get_finance_profile(profile_id)`.
3. **Authoritative schemas & draft command specs**: `list_public_contracts`, `get_public_contract` (or `pies://contracts/<filename>`), and `get_draft_command_schema(command_type=...)` before any `update_project_draft` call.
4. **Active user catalog**: `list_enabled_devices` (default summary cards; expand via `detail="full"` or `get_local_artifact(artifact_id, detail="full")`) and `list_available_plugins` (5-bucket summary; expand via `detail="full"` or `plugin_ref`).

## 2. Integrated Energy System Modeling Order

Follow this sequence when building or modifying a project via MCP:

1. **Create, inspect, or clone project**: `create_project` (confirm immutable 4-field baseline: `baseline_resolution`, `baseline_start_year`, `baseline_operation_years`, `baseline_scenario_mode`, plus `currency` in `CNY`/`USD`/`EUR`/`JPY`/`GBP` and optional `region` / `finance_template_id`) or `clone_project`. Discover and inspect existing projects with `list_projects` and `get_project` (default summary includes `draft.devices_summary[].ref`, `configs_status`, and `versions_summary`; expand via `device_name`, `sections`, or `detail="full"`; archive lifecycle: `archive_project`, `unarchive_project`).
2. **Prepare datasets (upload or Data Generators)**:
   - Inspect existing project datasets via `list_project_datasets`.
   - Clean local spreadsheets into canonical `ies.device-data` step CSV files (for both device data and energy price columns) using [`references/excel-cleaning-checklist.md`](references/excel-cleaning-checklist.md).
   - Call `create_dataset` then `upload_dataset_version` with inline `csv_text` or `csv_base64` (never pass local filesystem paths) and a concise verbatim `conversion_note`.
   - Or insert declarative `data_generator` recipes via `create_dataset(..., generator_recipe=...)` / `update_dataset_generator_recipe`, then call `regenerate_project_datasets` and poll `get_dataset_regeneration_status` to materialize immutable versions in DAG topological order (`delete_dataset` removes unreferenced datasets).
   - Call `get_dataset_profile` (with optional `column`, `window`, and `start`) to verify integral energy, peaks, calendar anchors, native-resolution representative windows, and quality hints before binding.
3. **Author topology & device economics**:
   - Inspect enabled device prototypes via `list_enabled_devices` (filterable by `category`, `tier`, `carrier`, `has_economics`, `tag`, `in_palette`, `pinned`, `q`; toggle member library flags with `set_artifact_preferences`).
   - Always check `get_draft_command_schema(command_type=...)` first, then apply ordered semantic commands via `update_project_draft`:
     - Clone a library prototype as a self-contained project node with `model.clone_prototype` (`prototype_id`; copies structure, constant defaults, and matches `regional_economics`), duplicate an existing node with `model.duplicate_device`, or write/modify self-contained inline nodes (`asset_origin` — never retired `kind` — `properties`, `interfaces`, `equations`, `predefined_interfaces` with optional `column`, `economics`, `extensions`) via `model.upsert_device`.
     - Connect ports by device `name` with `model.upsert_connection` and declare system blocks with `assembly.set_system_equations` (planning and assembly reference devices by `ref`).
   - Author device-bound `economics` directly inside the device node: `existing` devices take `energy_tariffs` (`constant` / `time_series` / `monthly_tiered` pricing and optional `max_capacity_charge`; to expand 12 monthly typical-day TOU curves into a full-horizon `data_full` price series, use `ies.data_generator.monthly_tou` in Data Management and bind via `time_series`); `new` devices take `construction[]` and `maintenance[]` (`annual_constant` / `annual_series` / `interface_flow`).
   - Node edits stay local to the project; call `save_device_to_library` only when you explicitly want to promote a project node into your reusable user device library (`user.<public_namespace>.device.<slug>`).
4. **Configure regional finance, planning, and calculation**:
   - Bind or inspect a regional generic `FinanceProfile` (apply a built-in regional template via `list_finance_templates` + `apply_finance_template`, or bind/register a profile via `set_project_finance_profile` using string business `profile_ref.id` from `list_finance_profiles`, `get_project_finance_profile`, or `register_finance_profile`), manage project-level `FinanceOverrides` (`save_project_finance_overrides`, `get_project_finance_overrides`, `clear_project_finance_overrides`), and inspect merged `EffectiveFinanceConfig` via `get_project_effective_finance`.
   - Read or save planning configs (`get_project_planning_config`, `save_project_planning_config` — `objective`, `variables`, optional `constraints`/`construction_units`, no `schema`/`schema_version` header) and 12-field calculation configs (`get_project_calculation_config`, `save_project_calculation_config` using exact `plugin@version` refs from `list_available_plugins`, verifying generator/solver `math_model` compatibility—including conditional capabilities such as `sos1`—and inspecting evaluator `indicators`/`factor_presets`/`parameter_presets` and binding `project_reference` `{instance_id}`/`{instance_id, interface}` and `factor_reference` Copy-on-Pick `{kind: "constant", value, unit}` or `{kind: "dataset_column", dataset_id, column}`).
   - Snapshot or roll back working state with `create_project_version` / `restore_project_version`.
5. **Validate & self-correct across 3 diagnostic channels**:
   - **Protocol/schema errors (`-32602`)**: Fix invalid types, enums, or conflicting selectors using `error.data.errors[].path` and `message`.
   - **Tool business errors (`isError: true`)**: Fix draft/config/permission/resource errors using `error.code`, `error.message`, `error.location.field`, and `error.fix_hint`.
   - **Project validation (`validate_project`, `isError: false`)**: Fix every blocking diagnostic in `report.diagnostics[]` (each carries `message` and `fix_hint`) until `report.blocks_submit == false`.
   - **Pre-submission engineering audit**: Before submitting (alongside `review_before_submission`), run the pre-submission checks in [`references/modeling-self-check-checklist.md`](references/modeling-self-check-checklist.md) (KCL/price-taker scope guard, bidirectional `flow_ab[t] * flow_ba[t] = 0` exclusivity, renewable curtailment slack, full Gregorian operating-horizon `system_equations` mass caps without manual re-weighting, and leap-year / O&M cost boundaries).
6. **Compute & decision loop (requires `allow_task_submission=true`)**:
   - Confirm with the engineer all mandatory top-level `evaluation` inputs (`evaluation_years`, `construction_period`, optional `operation_years` defaulting to `project_baseline.operation_years` and matching it if provided, `discount_rate`, `construction_payments` as an array of `{t, ratio}` objects where `t` is an integer payment year in `0..construction_period`, `ratio` is a JSON number, and all ratios sum to `1`, plus optional `comparison`). Do not pass retired `maintenance_expenses` in `evaluation` (maintenance belongs in `new` devices' `economics.maintenance[]`), and never fabricate engineering-economic assumptions silently.
   - Submit with `submit_task` (pinning the saved `config_revision`), browse and monitor with `list_project_tasks` and `get_task_detail`, inspect frozen snapshot inputs via `get_task_inputs`, and read sealed results via `get_task_result` (default summary includes `evidence_status`, `financial_summary`, `financial_absence`, `evaluation_reports_catalog`, `hourly_refs_summary`, and project-level `selection`; drill down with `financial_sections`, `sections`, or paginated `get_task_result_series`).
   - **Post-solve conservation & sanity self-check**: Before reporting or adopting results (alongside `analyze_task_results`), apply the post-solve checks in [`references/modeling-self-check-checklist.md`](references/modeling-self-check-checklist.md) (zero simultaneous bidirectional flow, full nodal & multi-carrier energy closure including reverse flows and standby losses, storage `E_init`/`E_end` SOC & efficiency accounting, full-horizon mass-cap verification, and fuel-only vs. CAPEX-inclusive cost boundaries).
   - Derive follow-up scenarios with `apply_task_result` (allowed on default credentials).
   - Use `cancel_task`, `retry_task`, `retry_task_evaluator`, and `select_task_result` (`adopt` / `reference`) only when authorized and requested.

## 3. Credential Scope, Annotations & Payload Boundaries

- **Tool annotations & output contracts**: Respect MCP `annotations` (`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`) across all 61 tools and `outputSchema` on the 14 core handoff tools.
- **Default MCP credentials**: Full read/discovery, project/draft/config/version authoring, payload dataset upload, validation, `apply_task_result`, and artifact validation/local-catalog import.
- **Compute-authorized credentials (`allow_task_submission=true`)**: Additionally enable `submit_task`, `cancel_task`, `retry_task`, `retry_task_evaluator`, and `select_task_result`.
- **Never exposed via MCP**: Project deletion, `/admin` governance/approvals, password changes, and MCP credential management. MCP tokens are rejected on general REST routes.
- **Pure payload exchange**: Always transmit CSVs, `.device.yaml`, and plugin packages via text, relative `files` map, or Base64 payload; never pass host or server filesystem paths.

## 4. Reference Checklists

- Non-standard Excel cleaning & `conversion_note` guidelines: [`references/excel-cleaning-checklist.md`](references/excel-cleaning-checklist.md)
- Device model & zero-SDK algorithm plugin authoring workflow: [`references/artifact-authoring-examples.md`](references/artifact-authoring-examples.md)
- Pre-submission modeling & post-solve conservation/sanity self-check: [`references/modeling-self-check-checklist.md`](references/modeling-self-check-checklist.md)
