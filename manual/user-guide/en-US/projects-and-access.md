# Projects and Access

## Project List and Workbench

The **Projects** page lists projects under your account ordered by most recent update, with filter tabs at the top for **All**, **Active**, and **Archived**. Each project is accessible only to its owner; to collaborate across a team, export a project package and share it with others to import.

Inside the project workbench, the top header consistently displays the project name, current version, currency, and autosave status, with the left sidebar providing feature navigation.

## Archiving and Deleting

- **Archive / Unarchive**: Sets a finished project to read-only while preserving all versions, tasks, and results. Click **Archive** in the project list or project settings and confirm; to resume editing, open the **Archived** list and click **Unarchive**.
- **Delete project**: Deletion is permanent and cannot be undone. Back up by exporting a project package or report beforehand. Click **Delete project**, verify the project name in the confirmation dialog, and confirm.

## Lightweight Project Clone

To derive a new scenario from an existing project without round-tripping through a full `.zip` project package export/import, use **Project Clone** directly in the workbench:

- **Entry points**: Click **Clone** in a project row on the **Projects** page (choose **Clone** to refresh the list or **Clone & open** to open the new project immediately), or click **Clone project** in the workbench top header to clone and open directly.
- **Naming**: The dialog pre-fills a default copy name; leaving the default unmodified delegates naming to the server, which enforces the 200-character limit and appends an incrementing suffix on duplicates. You may also enter any custom unique name.
- **What is copied**: The current editable working state—system model and topology, canvas layout, project-local custom device models, current finance/planning/calculation configurations, and current dataset version references (underlying immutable data blobs are shared by reference without duplicating files). **Historical tasks, project versions, and result evidence are not copied.**
- **Independence and status**: The cloned project belongs to the caller with **Active** status and edits independently of the source project. Owners can also clone an **Archived** project into a new editable active project.

## Project Package Sharing and Import

A project package (`.zip`) transfers or shares a complete project (including models, working draft, historical versions, datasets, and historical result evidence, excluding accounts and permissions):

1. **Export**: As the project owner, open **Exports** in the workbench and click **Export full project package** to download the archive.
2. **Upload Proposal**: On the **Projects** page, the recipient clicks **Import project package** and selects the `.zip` file. The system parses it and displays a proposal preview (original project name, currency, and number of staged objects).
3. **Confirm import**: Confirming creates a standalone new project owned by the importing user without overwriting the original or any existing project; cancelling aborts the import. If confirmation succeeds on the server while refreshing the project list times out, click the refresh button instead of confirming again.

If upload reports missing device models or calculation plugins, install and enable the listed IDs and versions in **Extensions (Models & Algorithms)**, then select the same package again. The official offline suite installs on first startup and is enabled by default for new members.

### Offline demo projects

- [Campus Heat Pump (ZIP)](/examples/campus-heat-pump.zip) includes a grid connection, electric demand, and a heat pump. It demonstrates heat-pump capacity planning.
- [Campus PV and Gas Heating (ZIP)](/examples/campus-pv-gas.zip) includes grid-connected PV, a gas boiler, and heat demand. It demonstrates PV capacity planning and financial evaluation.
- [Park 15-Minute Impulse Load & Demand Tariff (ZIP)](/examples/park-demand-15min-tariff.zip) demonstrates Recipe 2: 15-minute impulse load, Document 1583 105% contract-demand grace-band parallel grid channels, and battery peak shaving. It includes switchable project versions for the tariff modes (105% grace band, zero-grace contract demand, actual max demand, and transformer/Document 1192 capacity conversion); since time resolution is immutable per project, compare `15min` vs `1h` resolution by creating a separate `1h` project.
- [Phased Industrial Park Dual-Pressure Steam & N-1 (ZIP)](/examples/park-phased-steam-n1.zip) demonstrates Recipes 0/1/3: retained existing boiler variable O&M, dual-pressure steam PRV, limited-capacity pipe, phase-2 commissioning mask, and N-1 tiered curtailable load.
- [Multi-Tenant Green Power & Shared Storage Ledger (ZIP)](/examples/park-multi-tenant-green.zip) demonstrates Recipe 6: two legal-entity tenants, shared `battery@r5`, `period_relation` annual green-power ratio constraints, and `ies.evaluator.multi_tenant_ledger@1.0.0` Pro-rata carryover reconciliation.

Download a ZIP from the Help Center and import it using the steps above. You can clone it from the Projects list before submitting a calculation. Both demos include device-bound economics, a regional generic Finance Profile, a calculation config, and hourly data. For a trial run, use a construction period of 0 years, 1 operating year, a 1-year evaluation, an 8% (`0.08`) discount rate, and construction payments `[{"t":0,"ratio":1}]` (routine O&M and periodic overhauls are configured directly on `new` devices and are no longer entered at task submission).

## Project Versions and Historical Restore

The workbench continuously autosaves your working draft, **but autosave does not create permanent versions**. Use **Versions** in the left navigation to explicitly seal and restore project states:

- **Create version**: Click **Create version**, enter a version name and optional description, and seal the current draft into an immutable version (recorded as a manual save). Submitting a calculation task also automatically creates a snapshot version.
- **View details**: Click any version row to inspect its creation time, reason, baseline, and currency metadata.
- **Restore this version**: Click **Restore this version** in the version details and confirm. This creates a new version (all prior versions, tasks, and results remain unchanged) and restores the current editable draft along with finance and planning configuration pointers to that version's state. Restoring also works to roll back unsealed temporary draft edits made after the current version. Archived projects do not support restoration.

To adopt planning capacities solved by a calculation run, use **Apply scheme** on the **Results** page to derive a new version directly; see [Results and Exports](results-and-exports.md).

Next: [System Modeling](system-modeling.md).
