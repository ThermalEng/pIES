# MCP Collaboration Adapter

> Status: Effective Target Specification; Governing Authority: [Architecture Constitution](ARCHITECTURE_CONSTITUTION.md); Related Contracts: [API Adapter](modules/api.md), [Public Contracts](contracts.md), [Models and Algorithms](customization-center.md)

This chapter specifies the protocol boundary, purpose-scoped credentials, operation permission mapping, file payload handoff, and collaborative knowledge division for external AI clients connecting to pIES over the Model Context Protocol (MCP).

## Architectural Positioning and In-Process Stateless Transport

MCP is a **protocol transport adapter entry point** peer to frontend HTTP REST inside `backend/iesplan/api/`, invoking existing public `application` use cases directly and sharing the same identity permissions, domain validations, transaction boundaries, and computation pipeline:

```text
Frontend (Browser Session) ──→ REST Adapter (/api/*) ──┐
                                                       ├──→ Backend Application Use Cases ──→ Domain Modules & Pipeline
External AI Client (Bearer) ─→ MCP Adapter (/api/mcp) ─┘
```

- **Strict thin-adapter boundary**: Loopback HTTP calls inside `backend`, duplicate project/data/config/task validation logic, mechanical 1-to-1 mirroring of every REST route, standalone MCP microservices, resurrected proprietary SDKs, or embedded LLM/Agent runtime state machines are prohibited.
- **In-process stateless Streamable HTTP**: Exposed at `/api/mcp` as a stateless JSON-RPC 2.0 request–response endpoint reusing the existing reverse proxy and single control-plane deployment without cross-request SSE session state machines (JSON-RPC notifications return empty `202 Accepted`; `GET/DELETE /api/mcp` return `405 Method Not Allowed` signaling stateless operation).
- **Client compatibility scope**: Targets standard MCP clients capable of configuring a Streamable HTTP endpoint and a custom `Authorization: Bearer <token>` header; lightweight named credentials are used intentionally without embedding a full OAuth authorization server, so compatibility with clients mandating dynamic OAuth discovery/flows is not claimed.
- **Structured diagnostic mapping**: Protocol and framing errors return standard JSON-RPC error codes; domain and use-case errors (`AppError`, `DataValidationError`, etc.) map to structured tool error results (`isError: true`) preserving error codes, field locations, and diagnostics while suppressing stack traces, SQL, and host paths.

## Purpose-Scoped Credentials and Two-Layer Permission Intersection

MCP credentials are dedicated, purpose-limited credentials rather than long-lived browser window sessions, governed by the permission intersection:

```text
P_MCP = P_user ∩ P_token
```

MCP never grants privileges beyond the owning user; it only narrows the user's existing role and project `view`/`edit` permissions according to the credential's scope. Because administrator accounts also hold full engineer project-ownership capabilities, single-user local deployments only need **one** MCP credential issued under the administrator account for end-to-end project modeling, data upload, computation, and artifact import, while every operation marked `Denied` below (project deletion, `/admin` governance/approvals, and password or credential management) remains strictly blocked on `/api/mcp` even for administrators:

| Credential Attribute | Normative Semantics |
|---|---|
| Owning User | Bound to the issuing account, inheriting its role, project memberships, and artifact namespace |
| Credential Name | Identifies the target AI client or workflow |
| Credential Hash | Only a one-way hash is stored at rest; the plaintext token is returned once upon issuance |
| Compute & Decision Opt-In | Boolean toggle (`false` by default) gating compute task scheduling and scheme selection actions |
| Issued Time & Expiration | Records UTC issuance timestamp and optional expiry timestamp with automatic expiration |
| Revocation State | Supports independent per-credential revocation; invalidated uniformly upon account deactivation or password/credential-version rotation |

- **Bidirectional credential isolation**: `/api/mcp` accepts only `Authorization: Bearer <mcp_token>` and rejects browser session cookies; general `/api/*` REST routes reject MCP credentials so holders cannot bypass MCP tool boundaries via direct REST calls.
- **Revocation vs. in-flight tasks**: Revoking a credential, reaching expiry, or deactivating the user immediately rejects subsequent `/api/mcp` requests (routine verification remains read-only without per-request database write amplification); tasks already validly submitted and snapshot-frozen continue their normal task lifecycle without automatic cascade cancellation.

## Operation Scope and Use-Case Mapping

MCP preserves an unbroken workflow across discovery, dataset import, model/configuration draft authoring, version/configuration saving, full-project validation, and—when opted in—computation and result closure:

| Operation Category | Default Credential | Compute-Authorized Credential |
|---|---|---|
| Query platform engineering semantics, public contract schemas, Help Center docs, and regional `FinanceProfile`s | Allowed | Allowed |
| Query Device Library prototypes (categories/tiers/ports/default economics/seed series) and available stage plugins/`parameters_schema` | Allowed | Allowed |
| Query project lists, details, version history, task status, and sealed results/windowed step series | Allowed | Allowed |
| Create projects (with four-field immutable baseline `resolution`/`start_year`/`operation_years`/`scenario_mode`), lightweight clone (`clone`), and archive/unarchive (`archive`/`unarchive`) | Allowed | Allowed |
| Create datasets, upload canonical `# device_id`-free `step` CSVs (including `data_raw` and `conversion_note`), configure `data_generator` dataset recipes (`generator_recipe`), trigger unified project dataset topological generation, and query dimension profiles/windows | Allowed | Allowed |
| Edit canvas topology and self-contained device node drafts (Copy-on-Drop cloning, inline equation tweaks, Save-to-Library), finance/planning/calc configs, and save project versions | Allowed | Allowed |
| Run full-project assembly and configuration validation diagnostics | Allowed | Allowed |
| Apply solved planning parameters to derive a new project version and working draft (`apply-result`) | Allowed | Allowed |
| Static validation of device prototypes (`.device.yaml` / `.device.zip`) and plugin packages; standard local-catalog import, self-test diagnostics, and member install/palette preferences for approved ready artifacts | Allowed | Allowed |
| Submit formal computation tasks (`calc`/`optimization`), cancel (`cancel`), and retry failed tasks (`retry`) | Denied | Allowed |
| Retry individual failed evaluators (`evaluators/retry`) | Denied | Allowed |
| Record result adoption or reference baseline selection (`select`: `adopt`/`reference`) | Denied | Allowed |
| Delete projects (`delete`) | Denied | Denied |
| Instance administration, user management, ecosystem policy toggles, and artifact approval (`/admin`) | Denied | Denied |
| Password changes and issuing, modifying, or revoking any MCP credentials | Denied | Denied |

Operations marked `Denied` in both columns are not exposed on MCP and remain server-enforced via REST credential rejection; when a compute-authorized credential submits tasks or records scheme selections, all existing [Public Contracts](contracts.md#snapshots-and-asynchronous-contracts) `evaluation` inputs and snapshot-freezing rules apply in full alongside recorded MCP credential channel provenance.

## File Payload Handoff and Spreadsheet Export Boundary

CSVs cleaned from external spreadsheets, `.device.yaml` files, and plugin archives authored by an external AI reside on the client's filesystem rather than inside the `backend` container:

- **In-payload transfer only (no server path reads)**: MCP tools accept file contents solely via request payloads (UTF-8 strings, structured relative file maps, or Base64-encoded bytes) enforcing existing upload and archive size caps; **accepting arbitrary client-supplied file paths to read or write the server/host filesystem is strictly prohibited**, and no separate file-sync service is introduced.
- **Profile- and window-based series reads**: Large dataset series and solved step curves are inspected via `1.4.0` dimension-aware profiles, representative windows, and paginated `[start, end)` slices rather than dumping full multi-year arrays into context by default.
- **Numeric validation vs. spreadsheet export safety**: Canonical CSV numeric fields—including legitimate negative prices, negative temperatures, and bidirectional negative power flows—are validated strictly by existing numeric contracts; free-text fields such as `conversion_note`, project names, and device names are stored verbatim under normal length/type rules without heuristic character blacklists; at the spreadsheet (`.xlsx`) export boundary, all user- and evaluator-supplied strings are written explicitly as plain-text cells so spreadsheet applications never evaluate them as formulas.

## Artifact Development Validation and Approval Inheritance

MCP exposes two distinct operations for device model and algorithm plugin development:

1. **Stateless static validation**: Validates `.device.yaml` / `.device.zip` prototype packages or `plugin.yaml`/archive layout and public contract compatibility, returning structured diagnostics **without mutating the database or active local catalog**;
2. **Standard local-catalog import**: Reuses the exact import/upload use cases governed by [Models and Algorithms](customization-center.md#orthogonal-operating-modes-approval-toggle-and-direct-uninstall), inheriting `local_upload_requires_approval` and single-active-version rules verbatim—under required local approval, non-admin MCP submissions enter `pending_approval` without triggering image builds; approved/exempt submissions execute controlled builds and `--network=none` self-tests; duplicate ready versions return `409` (`build_failed` entries allow same-version replacement), with no parallel unapproved sandbox catalog.

## Collaborative Knowledge Division (Official Skill vs. MCP Prompts)

To guide external AI through multi-energy engineering workflows without creating duplicate specifications, ownership is partitioned as follows:

| Knowledge Layer | Sole Authoritative Source |
|---|---|
| File formats, field structures, units, and value constraints | `contracts/schemas/` and normative format pages |
| Two-layer localized engineering semantics for platform, devices, and plugins | `GET /api/deployment/semantics`, artifact declarations, and MCP discovery tools |
| Tool input/output schemas and execution diagnostics | `/api/mcp` tool declarations and structured responses |
| Interactive starter prompts for common workflows | Built-in MCP Prompts and read-only contract Resources on `/api/mcp` |
| Engineering modeling order, non-standard Excel cleaning methodology, and authoring walkthroughs | Downloadable official Skill package distributed statically with the product |

The official Skill package contains operational methodology, workflow ordering checklists, and representative engineering examples only—**manually duplicated JSON Schemas, parameter dictionaries, standalone validation scripts, or proprietary API client libraries MUST NOT be bundled inside the Skill**. The Skill is optional operational guidance rather than a runtime dependency; clients without Skill support can complete every workflow using `/api/mcp` tools, built-in Prompts/Resources, and public documentation alone.
