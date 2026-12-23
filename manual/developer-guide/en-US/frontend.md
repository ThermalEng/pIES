# Frontend and Help Center

> Status: Effective Blueprint; Code Boundary: `frontend/src/`; Governing Spec: [Architecture Constitution](ARCHITECTURE_CONSTITUTION.md)

The frontend maps public backend contracts into clear interactive screens and manages unsubmitted forms and UI display preferences; it holds no authoritative business state and does not replicate domain calculations or authorization logic client-side.

## Directory Layering and Dependency Direction

```text
app / pages → features → shared
```

| Layer | Responsibility | Constraint |
|---|---|---|
| `app` | Route wiring, global Providers, session lifecycle, error boundaries | Contains no concrete business form logic |
| `pages` | Organizes route-level user workflows and multi-feature composition | Does not assemble backend DTOs directly or invoke low-level HTTP clients |
| `features` | Owns a single capability's `contracts`, `model`, `form`, pure `mappers`, query/mutation hooks, and components | Features MUST NOT import each other's internal forms or caches |
| `shared` | Business-agnostic HTTP client, error parsing, formatting, i18n, and shared UI primitives | Depends on no business feature |

## Frontend-Backend Data Mapping Boundary

- **Type isolation**: Strictly separate `ResponseContract` (server JSON output), `RequestContract` (submission DTO), `FrontendModel` (frontend domain view), and `FormState` (unsubmitted input strings).
- **Pure mapper boundary**: Percentage display conversions (e.g., `8` ↔ `0.08`), form string parsing, and simple display unit conversions belong inside pure mappers covered by unit tests; canonical business values returned by the backend are consumed directly without re-validating internal fields client-side.
- **Appearance and local preferences**: Light/dark themes and Chinese/English language switching use unified semantic CSS variables (`color-scheme` and `document.lang` stay synchronized); language and theme preferences persist in browser local storage independently of accounts and projects and apply before first paint.

## State Management and Failure Handling

| State Type | Authoritative Owner | Examples |
|---|---|---|
| Server facts | Feature query/cache layer | Projects, drafts, tasks, results, device catalog |
| Unsubmitted edits | Feature form state | Parameter input text, staged upload files, in-progress edge edits |
| Transient UI state | Component local state | Dialog open/close, selected row, collapsed TOC |
| Navigation state | Router / URL | Current project ID, task ID, help chapter ID |

Core interaction rules:

1. **Distinguish states rather than guessing empty states**: Clearly distinguish "loading", "empty successful list", "network failure", "unauthorized", "state conflict (409)", and "server error". On failure, display the error and a retry action—never masquerade failures as "No data"; canvas saves and sign-in follow actual HTTP request results.
2. **Normal saves and edit protection**: Single-owner edits follow last-write-wins without requiring client-side optimistic locking or concurrent-conflict queues; on state conflicts (`409`) or validation errors (`400`/`422`), retain unsubmitted user edits and display field-level diagnostics near offending fields alongside a summary overview so the user can fix and resubmit or manually refresh.
3. **Sessions and async tasks**: Only real user interactions on visible pages trigger idle session renewal—background polling and auto-refresh do not keep sessions alive; task list and result polling stop upon leaving the page or reaching terminal task state; paginated step-curve fetching cancels stale requests so out-of-order responses never overwrite newer selections.
4. **Immutable result presentation**: Result metrics, financial breakdowns, construction decisions, calendar-month demand bills, and charts all render sealed facts of the chosen task without recomputing financials client-side or backfilling fields from the live project draft.

## Schema-Driven GUI and General Modeling

Following [Model Document and Backend Centric](architecture.md#model-document-and-backend-centric):

- **Coexistence of forms and full documents**: Structured forms support everyday parameter editing (including device sidebar economic tabs partitioned into "Physical & Data" and "Economics" by `existing` vs. `new`—where `existing` port tariffs list only currently wired unidirectional ports, preserve explicit `purchase` / `sale` contract directions, and bind price series uniformly via dropdowns, while `new` devices compose multi-category construction and three-kind maintenance items—as well as read-only locking of `project_baseline.operation_years`, a visual "Absolute / Difference (`difference`)" evaluation mode toggle, and a completed baseline task selector in the task submission dialog), while complete YAML editors cover human-authored engineering, tax, and calculation declarative documents (device models, planning config, system equations, regional finance profiles/overrides, and the full YAML document view of the 12-field `CalculationConfig`—transparently parsing pasted JSON as valid YAML 1.2, while individual structured plugin parameters inside the form also keep an inline JSON editor). Both manipulate the same backend document, preserving valid fields, raw plugin parameter types, and exact financial decimal strings across view switches without silently stripping fields outside a form allowlist. Stable interaction invariants include:
  - **Planning forms, dynamic numbering, and exact boundaries**: Planning objective presets match only when the expression set equals the canvas's actually configured cost components (emitting only configured terms and matching contractual `purchase` / `sale` direction), preserving all other expressions verbatim as custom; optimization scales and engineering constraints render dynamic order-based display numbers while **preserving all existing internal IDs verbatim** (assigning unique IDs only on creation; deleting, reordering, or toggling Form ↔ YAML never rewrites existing IDs); port-flow constraints reuse the shared expression parser's compound-unit constant support (emitting bare numbers for dimensionless values); the cascading cursor variable picker filters strictly by expression scope (`step_relation` excludes whole-horizon financial components); `construction_payments` preserves raw decimal input strings and sums exactly to `1`; diagnostics map active items and IDs back to current UI display numbers (resolving maintenance per-kind numbering from the item's actual `kind`).
  - **Device data bindings, tax routing, and single-currency quote localization**: Selecting a project region at creation auto-fills its recommended settlement currency and default currency-agnostic tax template (both independently editable); `predefined` interfaces and `time_series` tariffs inherit each version's own `source_mode`, and `max_capacity_charge` omits its child `tax_category` by default to inherit the port category; `default_tax_categories` solely populates default `tax_category` values (auto-selecting only when explicitly routed or uniquely matched, rendering the filtered selector when routes are absent or ambiguous, and showing a pending-review list instead of silently overwriting invalidated user selections); cross-currency and cross-region device drops follow "project region & single settlement currency + prototype quote currency, optional tax-basis declaration, and optional `quote_region` + manual-rate one-time localization", combining quote region with the Currency × Tax-Basis confirmation matrix (prompting for local tariffs on cross-region grid drops while allowing FX conversion for same-region cross-currency grids, saving explicitly converted price CSVs as new versions recording source currency, target currency, and actual rate in `conversion_note`, forbidding string currency replacement or implicit FX, and deferring automatic re-quoting).
- **Data-generator modal and dataset dependency DAG interaction**: Data Management retires the hardcoded sample modal in favor of a schema-driven "Insert / Edit Data Generator" modal powered by the chosen `data_generator` plugin's `parameters_schema`, `engineering_semantics`, and `data_reference` declarations—rendering `dataset_column` selectors across both uploaded source dataset columns and statically declared `output_contract` columns of other generators, automatically filtering by `unit_compatible_with` dimensional compatibility and disabling self and downstream dependent nodes to prevent cycles; saving the modal updates the generator recipe only without single-node execution, while a unified top-bar action triggers asynchronous project-wide topological generation with live node progress.
- **Self-contained device nodes, layered canvas palette, and Device Library Center**:
  - **Layered quick palette**: The Modeling Canvas left quick palette renders only installed prototypes with `in_palette = true` for the current member (`tier: generic` prototypes by default), grouped into 6 collapsible functional categories with star pinning (`pinned`), a `Generic / Specialized / All` filter, carrier color-dot filters, and a bottom "+ More from Device Library…" full-library drawer so specialized prefabs never overwhelm everyday modeling;
  - **Copy-on-Drop node operations**: Dropping a prototype clones a self-contained canvas node (automatically importing resolution-matching bundled seed series); the node inspector separates "Physical Parameters", "Economic Parameters", and a default-locked "Advanced: Ports & Equations" tab (unlockable to tweak a single node's ports and equations in-project without polluting the global Device Library), alongside one-click canvas node duplication and explicit "Save to Device Library" export (with checkboxes to bundle current economics and bound periodic/intraday series, defaulting to `tier: specialized`);
  - **Generic canvas geometry**: The canvas enforces only basic graph geometry and typing rules (blocking self-loops, duplicate edges, and `blind` port wiring while binding `predefined` ports to dimensionally compatible project data series inheriting each version's `source_mode`) and submits commands using real backend node and port IDs.
- **Unified save entry**: Device prototype, finance, and configuration documents authored via forms, Save-to-Library, or online editors serialize into complete documents and enter through the same backend parsing endpoint for validation and persistence.

### Browser Exploration and Automated Regression

Browser acceptance runs exclusively against real Chromium inside Docker, starting every scenario from page entry points using accessible locators and never bypassing tested steps via state injection:

- **Agent exploration**: When new features land or interactions undergo substantial refactoring, explore user paths, error prompts, and recovery flows in a real browser and codify confirmed critical paths into Playwright specs.
- **Automated regression**: Local development and CI share the exact same Playwright suite, data factories, and business assertions, differing only in orchestration environment variables; routine commits run directly impacted and adjacent specs, while releases and major architectural changes run the full suite. Every test report MUST state its commit baseline, executed scope, and uncovered areas.

## Help Center Mechanism

The top-bar "Help Center" reads `manual/` directly during the frontend build (`frontend/scripts/generate-help.mjs`) to generate a read-only `manifest.json`:

- `manual/SUMMARY.md` registers available locales, while `manual/SUMMARY.<locale>.md` defines the three top-level trees ("User Guide", "Developer Guide", "Changelog"), deriving stable cross-locale chapter IDs from file basenames.
- Supports deep links, heading anchors, previous/next navigation, collapsible mobile navigation, and keyboard focus management; the renderer renders repo-bundled static Markdown safely via React (with `dangerouslySetInnerHTML` prohibited and in-app routes for internal links) without layering untrusted-input sanitization pipelines over static repository documentation.
- Served completely statically at runtime, remaining readable even when the backend or database is unavailable; when a target locale is unavailable, explicitly lists available languages without silently substituting another language.

## Definition of Done

- Within each feature, `contract`, `model`, `form`, and `mapper` responsibilities are cleanly separated, with unit tests covering critical mapper boundaries;
- Loading, empty, error, conflict, and authorization states remain distinct and preserve unsubmitted edits;
- Canvas interactions, file exports, deep-link navigation, theme/language persistence, and keyboard/mobile layouts pass Docker Playwright acceptance;
- User-visible changes update the User Guide and Changelog in the same change.

## Engineering field guidance

Parameter and port guidance uses the active language, then any available translation. Fields without annotations display their identifier and any contract-defined unit and bounds. Annotated field labels and option paths show a subtle dotted underline and open a two-layer popover ("Definition" + "Engineering Impact" + option breakdowns) on mouse hover, keyboard focus, or click without extra question-mark icons, closing on `Esc` or outside clicks; platform-owned parameter guidance loads from the single authoritative contract endpoint `GET /api/deployment/semantics`. The device form edits common annotations in the current language. The YAML editor exposes all annotations and locales.
