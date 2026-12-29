# Device Model & Zero-SDK Plugin Authoring Workflow

> **Contract-First Rule**: Always call `get_public_contract` and `get_help_doc` (or read `pies://guide/extensions`, `pies://contracts/<filename>`, and `pies://manual/{locale}/{doc_id}`) before drafting any `.device.yaml` or `plugin.yaml`. Use the dedicated `author_device_model` or `author_algorithm_plugin` prompts for guided authoring. The snippets below illustrate workflow structure only and are not full schema definitions.

## 1. Self-Contained Device Prototype (`.device.yaml` / `.device.zip`)

### Workflow Steps

1. Read live contract & guide:
   - `get_public_contract(filename='device-model-1.0.0.schema.json')`
   - `get_help_doc(doc_id='device-model-yaml')`
2. Author a **self-contained prototype**: declare `device` (including required `category`, optional `tier: generic|specialized` and `tags`), `properties` (optionally annotated with `role: sizing|technical|constant`; generic `tier: generic` sizing properties should default to `value: null` and unbounded `valid_range.maximum: null`), `interfaces`, and declarative `equations`; optionally include default `asset_origin`, `constant` or `monthly` (12-month) `predefined_interfaces`, region-keyed `regional_economics`, and (in `.device.zip` archives) `README*.md`, `CHANGELOG*.md`, and `assets/*` schematics (legacy single-block `economics` and bundled `data/*.csv` files are prohibited). Never embed regional tax rules, depreciation schedules, tolerances, or executable code paths inside prototypes.
3. Provide concise bilingual (`zh-CN` / `en-US`) or single-language engineering semantics where helpful (precise definition + engineering impact, especially port sign direction).
4. Run side-effect-free static validation first:
   - Call `validate_device_model(yaml_text=...)` (or `yaml_base64=...` / `zip_base64=...` for `.device.zip`).
   - Iterate until `valid == true`. This never writes to the database or changes active instance artifacts.
5. Import into the standard local catalog when ready:
   - Call `import_device_model(yaml_text=..., revision=1)` (or `zip_base64=...` for `.device.zip`, preserving `meta.yaml` revision when present).
   - Respect approval and single-active-version rules: if `local_upload_requires_approval` is enabled on the instance, non-admin imports enter `approval_status="pending"` awaiting administrator approval; re-importing the same `stable_id` + `revision` returns a conflict (`409`), while a higher `revision` upgrades the active entry (without affecting existing self-contained project nodes).
   - Check status anytime via `list_local_artifacts` / `get_local_artifact`. Once approved and `install_status == "ready"`, call `install_local_artifact(artifact_id=...)` to install and enable it for your account (and optionally adjust `set_artifact_preferences` for `in_palette` / `pinned`).

### Minimal Structural Sketch (Illustrative Only)

```yaml
schema: ies.device-model
schema_version: "1.0.0"
device:
  id: acme.device.example_boiler
  category: conversion
  tier: generic
  names: {zh-CN: 示例锅炉, en-US: Example Boiler}
asset_origin: new
properties:
  efficiency:
    value: 0.92
    unit: "1"
    valid_range: {minimum: 0.5, maximum: 1.0}
interfaces:
  gas_in: {type: in, carrier: natural_gas, unit: kW, valid_range: {minimum: 0, maximum: null}}
  heat_out: {type: out, carrier: heat, unit: kW, valid_range: {minimum: 0, maximum: null}}
equations:
  variables: {}
  relations:
    - id: thermal_conversion
      expression: "heat_out[t] = gas_in[t] * efficiency"
```

## 2. Zero-SDK Process-Based Algorithm Plugin

### Workflow Steps

1. Read live contracts & guide:
   - `get_public_contract(filename='plugin-1.0.0.schema.json')`
   - Target stage output schema via `list_public_contracts` / `get_public_contract` (e.g., `evaluation-report-1.0.0.schema.json` or `engineering-solution-1.0.0.schema.json`)
   - `get_help_doc(doc_id='algorithm-plugin-package')`
2. Design a **zero-SDK CLI process**:
   - Read standardized flat inputs from `PIES_WORK_IN` (default `/work/in`, including `parameters.json`, `request.json` with `time_axis`, `unit_conversions`, and `series_manifest.parameters`) and write contract-compliant outputs to `PIES_WORK_OUT` (default `/work/out`; evaluators may emit bilingual `{"zh-CN": ..., "en-US": ...}` labels in `ies.evaluation-report@1.0.0`).
   - Generators and solvers may declare `math_model` (`problem_type`/`required_capabilities`/`conditional_capabilities` for generators; `supported_problem_types`/`supported_capabilities` for solvers) for many-to-many mathematical capability matching; generators declaring `math_model` must also emit instance-level `math_model` in `bundle/bundle.yaml` without solver-specific sidecar hint files.
   - Evaluators/algorithms may declare `indicators` (`evaluator` only), `factor_presets`, `parameter_presets`, and `parameters_schema` annotations (`unit`, `project_reference`, `factor_reference`, `data_reference`).
   - Declare `runtime.entrypoint` as a direct command array (e.g., `["python3", "main.py"]`), declare `compatibility.pies`, and never bundle `Dockerfile` or `.dockerignore`.
   - Include deterministic offline self-test cases (`tests`) using relative paths inside the package.
3. Run side-effect-free static validation first:
   - Call `validate_plugin_package(files={"plugin.yaml": ..., "main.py": ..., ...})` or `validate_plugin_package(zip_base64=...)`.
   - Iterate until `valid == true`. Zero database writes and zero image builds happen during validation.
4. Submit through the standard local catalog pipeline:
   - Call `import_plugin_package(files=...)` or `import_plugin_package(zip_base64=...)`.
   - Inherited governance rules:
     - When `local_upload_requires_approval` is enabled, non-admin submissions stop at `approval_status="pending"` without building an image until an administrator approves them.
     - When approved (or when approval is disabled / caller is admin), pIES runs controlled image build and `--network=none` offline self-tests.
     - Inspect build/self-test status and diagnostics with `get_local_artifact(artifact_id=...)`. Once `approval_status == "approved"` and `install_status == "ready"` (for example after administrator approval or `wait_for_build=false`), call `install_local_artifact(artifact_id=...)` to install and enable the plugin for your account so it appears in `list_available_plugins`.
     - If a build or offline self-test fails (`install_status="build_failed"`), fix the package and re-submit the same version; once `install_status="ready"`, same-version overwrites are rejected (`409`) and updates must bump `version`.

### Minimal Package Layout (Illustrative Only)

```text
plugin.yaml
main.py
tests/
  case1/
    in/request.json
    expected/evaluation_report.json
```
