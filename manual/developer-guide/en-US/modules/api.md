# API Adapter

> Code Boundary: `backend/iesplan/api/`; Transport Specifications: [Public Contracts](../contracts.md), [MCP Collaboration Adapter](../mcp.md)

`api` is a pure transport adapter layer hosting both frontend HTTP REST routes and the in-process stateless Streamable HTTP MCP entry point (`/api/mcp`) for external AI clients, translating route or JSON-RPC parameters, isolated auth contexts, and request payloads into application use-case commands, and mapping application results or errors into contract-compliant responses. The test for clean adapter responsibilities is: **calling the same use case via REST, MCP, CLI, or a background command requires extracting zero business logic from adapters, and loopback HTTP calls inside the backend are strictly prohibited.**

## Responsibilities and Boundaries

- **Responsible for**: FastAPI route definitions and stateless `/api/mcp` protocol unpacking, media-type and payload-size limits; strictly isolated authentication dependency resolution (window session Cookie/Bearer serves general REST only, purpose-scoped MCP credentials serve `/api/mcp` only, producing caller contexts free of raw secret material); Pydantic request/response DTO validation; semantic top-level wrapper keys, MCP tool results, and standard error envelopes; and session/permission-checked controlled streaming downloads.
- **Not responsible for**: Importing or querying ORM models directly, constructing object storage paths, issuing `commit`/`rollback`, chaining multiple application use cases, or returning legacy-plus-new union responses.

## Request Processing Pipeline

```text
HTTP Request
  ↓ Pydantic DTO structural validation (types, required fields, reject undeclared fields)
  ↓ Auth dependency → construct ActorContext (raw credentials never enter business layers)
  ↓ Build command & invoke single application use case
ApplicationResult / AppError
  ↓ Serialize semantic top-level wrapper (OpenAPI / response_model) or standard error envelope
HTTP Response (200 / 201 / 202 / 204 / 4xx / 500)
```

## Development and Verification Standards

- **Unified wrappers and status codes**: Successful JSON responses use semantic top-level keys (`{items, total}` or `{items, next_cursor}` for lists), prohibiting generic `{data, meta}` wrappers, enforced via FastAPI `response_model` schemas and endpoint contract tests; `400` handles domain rule violations, `422` handles structural/schema rejections, and `409` handles business state conflicts such as duplicate names or duplicate artifact versions (full details in [HTTP Semantics](../contracts.md#http-semantics)).
- **Field and precision safety**: Uniform `snake_case`, opaque string IDs, decimal fixed-point strings for exact currency amounts, and strict suppression of internal paths, stack traces, and SQL details.
- **OpenAPI as sole field source**: When adding or modifying endpoints, align the application use case and Pydantic `response_model` first, let the running app emit OpenAPI automatically, and add tests covering permissions, status codes, error envelopes, and critical value round-trips.

## Plugin Compatibility and Instance Upgrade Endpoints

Used for pre-entry project checks and explicit plugin-instance upgrades (policy and lifecycle in [Public Contract Compatibility and Data Migration Policy](../compatibility-and-migration.md#52-plugin--project-instance-three-entry-upgrade-lifecycle)):

- **`GET /api/projects/{project_id}/plugin-compatibility`** (requires project `view` permission)
  - Response: `{project_id, compatible, upgradeable_count, incompatible_count, items}`
  - `items[]` fields: `instance_key`, `scope` (`calc_config` / `data_generator`), `slot` (`generator` / `solver` / `algorithm` / `evaluator` / `null`; `null` for `data_generator`), `dataset_id`, `dataset_name`, `kind`, `stable_id`, `is_official`, `instance_version`, `installed_version`, `status` (`compatible` / `upgradeable` / `incompatible`), `upgrade_mode` (`auto_compatible` / `plugin_script` / `null`), `reason_code`, `message`, `via_deprecated_wrapper`.
- **`POST /api/projects/{project_id}/plugin-compatibility/upgrade`** (requires project `edit` permission)
  - Optional request body (`extra="forbid"`): `{target_keys?: string[] | null}` (when omitted or `null`, upgrades all upgradeable instances in the project; when provided, upgrades only the specified `instance_key`s).
  - Response: `{project_id, upgraded, failed, calculation_config_revision, report}`
    - `upgraded[]`: `instance_key`, `scope`, `slot`, `dataset_id`, `dataset_name`, `kind`, `stable_id`, `is_official`, `from_version`, `to_version`, `upgrade_mode`;
    - `failed[]`: `instance_key`, `stable_id`, `from_version`, `to_version`, `reason_code`, `message`;
    - `calculation_config_revision`: newly created calculation config revision number (`null` if unchanged); `report` is the refreshed `plugin-compatibility` payload.

## Dataset Endpoints

- **`GET /api/projects/{project_id}/datasets/{dataset_id}/versions/{version_no}/download`** (requires project `view` permission)
  - Verifies project read access, dataset ownership within `project_id`, and version existence, then returns the raw CSV bytes of the version's `file_kind="data"` file (`Content-Type: text/csv; charset=utf-8`).
  - Sets `Content-Disposition: attachment` with a safe ASCII `filename` fallback plus RFC 5987 UTF-8 `filename*` derived from the dataset name and `_v{version_no}.csv`; returns `404` when the dataset belongs to another project or the dataset/version/data file does not exist.
