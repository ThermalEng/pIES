# pIES Developer Guide

This guide is organized into two layers: the **in-app Help Center** bundles file format standards, public contracts, extension/plugin specs, MCP integration, and deployment guides for extension authors, integrators, and operators; **core source-code contributor docs** (Architecture Constitution, System Architecture Blueprint, 14 backend module manuals, and frontend internals) remain in the GitHub source repository.

## Extensions, File Formats, and Public Contracts (Bundled in Help Center)

1. [File Format Standards](file-formats.md): Specifications for self-contained device prototypes (`.device.yaml` / `.device.zip`), `# device_id`-free data CSV, finance YAML, self-contained assembly YAML, calculation configuration, Solver Bundle, and project packages.
2. [Public Contracts](contracts.md): HTTP/JSON conventions, error envelopes, unit and time baselines, asynchronous tasks, and result reading contracts.
3. [Compatibility and Migration Policy](compatibility-and-migration.md): Product semantic versioning, frozen `1.0.0` public contract baseline, forward data migration/rollback boundaries, and third-party artifact compatibility rules.
4. [Extension System](extensions.md): Extension mechanisms for device content, equation capabilities, computation providers, and storage adapters.
5. [Models and Algorithms](customization-center.md): Specification for the layered Device Prototype Library, algorithm plugins, and the independent public pIES Market.
6. [MCP Collaboration Adapter](mcp.md): In-process Streamable HTTP MCP boundary, purpose-scoped credentials, operation permission matrix, file handoff, and official Skill rules.
7. [Deployment and Operations](deployment.md): Docker containerized deployment, unified configuration, worker concurrency and solve isolation, health diagnostics, and backup/recovery.

## Index by Extension & Integration Task

| Task | Reference Documentation |
|---|---|
| Adding device prototypes or maintaining the layered Device Library catalog | [Device Model YAML and Prototype Package](formats/device-model-yaml.md), [Models and Algorithms](customization-center.md) |
| Authoring/validating generic device/price time-series CSVs or data-generator plugins | [Device Data CSV](formats/device-data-csv.md), [Price Series CSV](formats/price-series-csv.md), [Algorithm Plugin Package](formats/algorithm-plugin-package.md) |
| Self-contained assembly graph, inline device economics, port boundaries, and system equations | [Assembly YAML](formats/assembly-yaml.md), [Network Boundaries and System Equations](formats/network-relations.md) |
| Regional generic tax rules, tax categories, named amounts, and project evaluation | [Finance YAML](formats/finance-yaml.md), [Named Amounts, Payments, and Assets](formats/finance-relations.md) |
| Evaluation scope, frozen baselines, and maintenance ownership | [Public Contracts](contracts.md#evaluation-scope-and-frozen-baseline), [Annual Maintenance Sources](contracts.md#annual-maintenance-sources) |
| Mathematical problem formulation, Solver Bundle, and calculation config | [Solver Bundle](formats/solver-bundle.md), [Calculation Config](formats/calculation-config.md) |
| External AI client MCP integration, scoped credentials, and Skill boundaries | [MCP Collaboration Adapter](mcp.md) |
| Docker deployment configuration, health checks, and backup/recovery | [Deployment and Operations](deployment.md) |

## Core Source Contributor Documentation (GitHub Repository Only)

Before modifying pIES backend or frontend core source code, consult the full maintainer specs in the GitHub repository:

- [Architecture Constitution (`ARCHITECTURE_CONSTITUTION.md`)](https://github.com/ThermalEng/pIES/blob/master/manual/developer-guide/en-US/ARCHITECTURE_CONSTITUTION.md): Global mandatory principles and conflict resolution precedence.
- [System Architecture Blueprint (`architecture.md`)](https://github.com/ThermalEng/pIES/blob/master/manual/developer-guide/en-US/architecture.md): System layering, end-to-end business chains, module boundaries, and dependency direction.
- [Module Development Manual (`module-development.md` & `modules/*.md`)](https://github.com/ThermalEng/pIES/blob/master/manual/developer-guide/en-US/module-development.md): Detailed boundaries for all 14 backend modules.
- [Domain Model (`domain-model.md`)](https://github.com/ThermalEng/pIES/blob/master/manual/developer-guide/en-US/domain-model.md), [Frontend & Help Center (`frontend.md`)](https://github.com/ThermalEng/pIES/blob/master/manual/developer-guide/en-US/frontend.md), and [Normative Index (`normative-index.md`)](https://github.com/ThermalEng/pIES/blob/master/manual/developer-guide/en-US/normative-index.md).
