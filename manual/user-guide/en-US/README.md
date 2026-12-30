# pIES User Guide

> **Built-in Help Center Scope**: This in-app reference ships offline plain-text rules, file format specs, and troubleshooting guides (also serving as the runtime knowledge base for AI assistants via MCP). For illustrated tutorials, downloadable starter cases, and FAQs, visit the project portal and online docs at [ThermalEng/pIES](https://github.com/ThermalEng/pIES).

This guide is designed for planning engineers, energy engineers, and system administrators using pIES for the first time, organized in the order of operations in the graphical user interface (GUI). Page buttons and prompts correspond to the current English interface; for core concepts and version limits, see [Concepts, Units, and Current Limits](concepts-and-limits.md).

## Chapter Navigation

1. [Getting Started](getting-started.md): Sign in, session and appearance preferences, create your first project, and walk through the workflow.
2. [Projects and Access](projects-and-access.md): Project list, archiving and deletion, project package sharing, version creation, and restoration.
3. [System Modeling](system-modeling.md): Device configuration on the canvas, model parameters and predefined interfaces, device-bound economics (`economics`: existing port energy tariffs and new construction/maintenance costs), port connections, canvas validation, `/custom`, and official reference device models.
4. [Data Preparation](data-preparation.md): Template download, uploading device data and price series, quality diagnostics, and binding in System Modeling.
5. [Calculation Configuration](calculation-configuration.md): Regional generic Finance Profile and Project Overrides (YAML), planning objectives and constraints, and the 12-field calculation config with dynamic stage catalog and parallel evaluators.
6. [Validation and Tasks](validation-and-tasks.md): Full project validation, evaluation confirmation with visual absolute/difference comparison selection, unidirectional staged pipeline execution, task submission, progress observation, retries, and troubleshooting.
7. [Results and Exports](results-and-exports.md): Interpreting solver status, financial evaluation, self-describing evaluation reports, single-evaluator retry, step curves, baseline differences, applying schemes, and exporting reports.
8. [Accounts, Administration, and Troubleshooting](administration-and-troubleshooting.md): Personal settings, administrator account/ecosystem/audit operations, upgrade notes, and common error troubleshooting.
9. [Concepts, Units, and Current Limits](concepts-and-limits.md): Core version concepts, unit and time conventions, and current version boundaries.
10. [Standard Modeling Recipes (Zero-Code)](modeling-recipes.md): Retained-asset variable O&M, locked-capacity & N-1 checks, phased commissioning, PV degradation/clipping, shared area, and multi-tenant green billing (Recipes 0, 1, 3, 4, 5, 6).

## Standard Business Workflow

```text
Sign in → New project → System Modeling → Data → Calc Config
        → Validation → Submit task → Results → Apply scheme / Export
```

Return to the [Official Documentation Portal](../../README.md) or [Project Entry](../../../README.md).
