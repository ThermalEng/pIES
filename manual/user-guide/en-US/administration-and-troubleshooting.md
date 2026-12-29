# Accounts, Administration, and Troubleshooting

## Personal Settings

Click **Settings** in the top navigation to switch the interface language, toggle light/dark mode, change your sign-in password, manage personal **MCP Credentials**, and inspect the **About pIES** card at the bottom of the page (displaying the official pIES logo, running version, official website, GitHub source repository, copyright notice, MPL-2.0 license, and Trademark & Brand Policy links). Changing your password requires entering your current password and confirming the new password twice; after saving, you must sign in again. *(Self-service password recovery is not available in the current GUI; contact an administrator to reset a forgotten password.)*

### Managing MCP Credentials

1. **Prerequisites**: Sign in and open the **MCP Credentials** card under **Settings** (`/settings`).
2. **Issue a credential**: Enter a client-identifying **Credential name**, choose an **Expiration** (`30 days`, `90 days`, or `Never expires`), optionally check **Allow compute task submission & scheme selection** (off by default), and click **Create MCP credential**.
3. **Copy one-time token and client snippet**: Upon creation, the page displays the one-time `pies_mcp_` plaintext token and a ready-to-paste Streamable HTTP client JSON snippet pointing to `/api/mcp`; closing or reloading the page hides the plaintext permanently.
4. **Revocation and permission scope**: Click **Revoke** on any active entry to block subsequent `/api/mcp` calls immediately (other active credentials and already-submitted in-flight tasks remain unaffected); changing/resetting passwords or deactivating the account invalidates all MCP credentials for that user. MCP credentials work exclusively with `/api/mcp` (rejected on general REST endpoints): default credentials allow engineering discovery, project create/clone/archive, dataset creation and in-payload `step` CSV upload (with verbatim `conversion_note` provenance), draft (including device-bound economics), finance/planning/calculation config and version authoring, full validation, sealed result inspection, deriving a new version from a solved plan (`apply-result`), and side-effect-free static validation plus standard local-catalog import and diagnostic inspection for device models and algorithm plugins (inheriting `local_upload_requires_approval`, controlled image builds, `--network=none` offline self-tests, and same-version retry after `build_failed`); credentials with compute authorization additionally allow submitting formal `calc`/`optimization` tasks (enforcing all mandatory `evaluation` confirmation inputs and recording MCP channel provenance in the frozen snapshot), cancelling/retrying tasks, retrying individual evaluators, and recording `adopt`/`reference` scheme selections. Project deletion, `/admin` governance/approvals, and password or MCP credential management are never exposed via MCP.
5. **Official MCP Workflow Skill Package (optional)**: Download the [Official pIES MCP Workflow Skill Package (ZIP)](/skills/pies-mcp-workflow.zip) (also linked in **Settings** under **MCP Credentials** and in the Help Center sidebar) to give external AI clients concise modeling order, non-standard Excel cleaning checklists, and extension authoring steps. The package carries operational methodology only—without copied JSON Schemas, parameter dictionaries, or private API clients—and clients without Skill support can still complete the full workflow via `/api/mcp` tools, Prompts, and Resources.

## Administrator Operations

Administrator accounts also include full engineer project-ownership capabilities (signing in lands on the administrator's own **Projects** list where they can create, import, clone, edit, and run computations on their own projects; on projects owned by others, administrators retain read-only inspection and archive/delete lifecycle control without editing another user's draft). Single-account local deployments therefore only need the administrator account and **one** MCP credential for modeling, computation, and artifact workflows, while all `/admin` governance and approval actions remain Web-only and are never exposed via MCP.

- **Accounts** (**Accounts** in top navigation): View all accounts and deactivate, reactivate, reset passwords for, or delete non-built-in accounts. Resetting a password generates a one-time temporary password and revokes all active sessions for that user. Deleting an account permanently deletes all projects it owns (the confirmation dialog previews the affected project list; export backups beforehand).
- **Settings** (**Settings** in top navigation): Toggle self-registration on the sign-in page, inspect object storage used space and object count, and inspect component health and current product version.
- **Sources & Approval** (**Extensions** → **Sources & Approval** tab, `/custom?tab=admin`, admin-only):
  - Manage the **two orthogonal switches**: `market_mode` (`local` offline mode vs `online` public market mode) and `local_upload_requires_approval` (uniformly governing non-admin local `.device.yaml` / `.device.zip` / `.algorithm.zip` imports across both modes to prevent policy bypasses);
  - Configure single-source external URLs: `pip_index_url` (passed solely via `--index-url` during plugin builds when non-empty), `market_index_url` (pre-configured with the official market `https://market.pies.maopao.fun/index.json`), and optional `submission_gateway_url` (pre-configured with the official gateway `https://api.pies.maopao.fun`; never contacted in `local` mode);
  - Review the pending approval queue (approve to trigger build/self-test, or reject with reason) and inspect, disable, or uninstall local catalog entries with best-effort plugin image cleanup (historical frozen snapshots and sealed evidence remain unaffected).
- **Audit log** (**Settings** → **Audit Log** tab, `/settings?tab=audit`, admin-only): Read-only cursor-paginated inspection of key system change audit events filtered by action or entity type/ID (inaccessible to standard engineers). *(Online backup/restore and storage reconciliation buttons are not exposed in the GUI; operators perform those procedures on the server side.)*

### Version Upgrades and Ecosystem Troubleshooting

- **Upgrade playbook**: Before upgrading to `1.9.0`, drain all `queued`/`running`/`cancelling` tasks, run database migrations (including `v1_9_0_self_contained_prototypes`, which follows the pre-`2.0` single-current-contract policy by cleaning up legacy unmigrated drafts and retired model-template/project-model tables), and rebuild via `docker compose up -d --build`. Historical sealed result evidence (`Evidence`) remains strictly read-only and is never rewritten.
- **Upgrading official plugins on existing instances (e.g., `ies.generator.milp@1.0.0`, `ies.solver.highs@1.16.3`, and `ies.evaluator.finance@1.3.2`)**: Starting in `2.0.0`, restarting after an image upgrade runs incremental official-suite convergence automatically—upgrading active `offline_import` official artifacts and refreshing compatibility metadata while strictly respecting admin-disabled/uninstalled artifacts (never resurrecting them) and preserving per-member enablement preferences (when upgrading to `2.2.0`, `ies.generator.milp` inherits admin disablement, non-builtin overrides, and per-member preferences from legacy `ies.generator.highs_milp` and migrates editable project calculation configs automatically). Upgrade paths by environment:

  | Environment | Upgrade Method |
  | --- | --- |
  | Fresh deployment / image upgrade restart | Automatically installs or incrementally upgrades bundled `ies.generator.milp@1.0.0`, `ies.solver.highs@1.16.3`, and `ies.evaluator.finance@1.3.2` on startup (preserving admin disable records and member preferences) |
  | Online existing instance | Upgrade via `pies-ops upgrade` or directly install/upgrade official plugins from the Market |
  | Offline or manual single-plugin import | Extract the official plugin ZIP from the updated image and upload via the existing local upload entry |

  - **Manual single-plugin offline import steps** (when upgrading one plugin selectively or in air-gapped environments):
    1. Drain all `queued`/`running`/`cancelling` in-flight tasks before upgrading so old plugin image cleanup cannot disrupt running jobs (historical sealed evidence is never rewritten).
    2. Rebuild and start the updated containers (`docker compose up -d --build`), then extract the bundled official plugin archive from the backend container:
       ```bash
       docker compose cp backend:/app/official-suite/ies.generator.milp-1.0.0.algorithm.zip ./
       docker compose cp backend:/app/official-suite/ies.solver.highs-1.16.3.algorithm.zip ./
       docker compose cp backend:/app/official-suite/ies.evaluator.finance-1.3.2.algorithm.zip ./
       ```
    3. Import the ZIP through the existing algorithm plugin local upload entry under **Extensions → My Creations / Drafts** (approving in **Extensions → Sources & Approval** if `local_upload_requires_approval` is enabled), and wait for the build and offline self-test to pass.
    4. Confirm member installation and enabled status, then verify `ies.generator.milp@1.0.0`, `ies.solver.highs@1.16.3`, and `ies.evaluator.finance@1.3.2` in each project's **Calc Config**, save, and re-run computation.
- **Plugin build or self-test failure (`build_failed`)**: Check diagnostics in the `/custom` local submissions table; contact your administrator to inspect `pip_index_url` or build container logs under **Extensions → Sources & Approval**.
- **Remote market load error**: Under `online` mode, unreachable `market_index_url` endpoints surface explicit errors with a retry button rather than masking failures as empty catalogs; already-installed local artifacts remain usable.

## Common Troubleshooting

### Page Fails to Load or Reports Network Error

Check local connectivity and click **Retry**. If sign-in or saving fails with a network error, keep the current page open, restore connectivity to the server, resubmit, and verify the autosave status and canvas state afterward.

### Validation Fails or Task Submission Is Blocked

Check connection topology, predefined data source references, and device-bound economics (`economics` and referenced `tax_category` IDs) in **System Modeling**, uploaded dataset versions in **Data**, and saved revisions across **Finance**, **Planning config**, and **Calc Config**, then resolve each blocking diagnostic reported on **Validation**.

### Task Remains Queued Long or Shows Running After Host Restart

Refresh task details and ask an administrator to check **Service health** on **Settings**; do not submit duplicate tasks. Tasks that continue running across brief network drops or sleep resume publishing under their existing attempt once connectivity returns. If the host or control plane restarted, `backend` automatically sweeps leftover ephemeral containers on startup and marks interrupted active attempts as failed so you can inspect diagnostics and click **Retry task** (resuming from committed stage checkpoints; if interrupted mid-solve, unsaved solver search trees restart from the generated bundle) or submit a new task.

### Task Failed, Timed Out, or Exhausted Resources

Inspect the business note and diagnostic location in task details:

- **Input or model error**: Follow the diagnostic hint to fix the model, dataset, or configuration, then submit a new task.
- **Timed out**: Check whether model scale is too large or `Time limit (s)` is too short, adjust the limit in **Calc Config**, and submit a new task.
- **Resource exhausted**: Ask an administrator to verify and increase container memory limits before clicking **Retry task**.

### Results Fail to Load or Show Unexpected Empty States

Refresh and verify the selected task and filters first. If expected data consistently fails to load, record the following information for your administrator (never include passwords, tokens, or sensitive business screenshots):

1. Product version and current page name;
2. Project ID and task ID;
3. Exact diagnostic code, displayed message, and request trace ID;
4. Reliable reproduction steps.
