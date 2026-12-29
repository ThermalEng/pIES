"""Pick pIES tests from a PR's changed paths. stdlib only; run in Docker."""

from __future__ import annotations

import argparse
import ast
import json
import posixpath
import re
from fnmatch import fnmatch
from functools import cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = ROOT / "backend/tests"
E2E_DIR = ROOT / "frontend/tests/e2e"
OFFICIAL_DIR = ROOT / "market/tests/official_suite"
EXTERNAL_DEVICE = "device-yaml-extension.spec.ts"
DEVICE_DATA = "device-data-csv-gui-submit.spec.ts"
STAGE_CONTRACT = "test_stage_contract_compatibility.py"
CONTRACT_TESTS = {
    "calculation-config": ("test_calculation_config_schema.py", "test_task_config_revision.py", STAGE_CONTRACT),
    "solver-bundle": ("test_solver_bundle_schema.py", "test_worker_compute_chain.py", STAGE_CONTRACT),
    "device-model": ("test_device_model_v2.py", "test_device_model_v2_invalid_fixtures.py",
                     "test_device_prototypes.py"),
}
SMOKE_BACKEND = "test_smoke.py"
SMOKE_BROWSER = "infra.spec.ts"

# The areas intentionally follow public subsystem boundaries, not test internals.
# Each area is a bounded group, not the entire suite.
BACKEND_GROUPS = {
    "auth": ("test_auth_api.py", "test_security_regression.py", "test_mcp_s1.py"),
    "admin": ("test_auth_api.py", "test_security.py"),
    "project": ("test_project_*.py", "test_device_prototypes.py"),
    "package": ("test_package_*.py", "test_wave2_c_packages.py", "test_device_prototypes.py"),
    "config": ("test_config*.py", *CONTRACT_TESTS["calculation-config"], "test_wave2_a_configuration.py"),
    "datasets": ("test_dataset_api.py", "test_device_data_v2.py", "test_device_data_upload.py", "test_device_prototypes.py"),
    "devices": (
        "test_device_model_v2*.py",
        "test_device_prototypes.py",
    ),
    "modeling": ("test_modeling_contract2.py", "test_equation_grammar.py", "test_expression.py"),
    "assembly": ("test_assembly_*.py", "test_wave1_assembly.py", "test_device_economics_inputs.py"),
    "finance": ("test_finance*.py", "test_financial*.py", "test_device_economics_inputs.py"),
    "planning": ("test_planning_*.py",),
    "computation": ("test_computation_boundary.py", "test_generator_registry.py", STAGE_CONTRACT,
                    "test_calculation_config_schema.py", "test_solver_bundle_schema.py",
                    "test_device_economics_inputs.py", "test_device_prototypes.py"),
    "results": ("test_results_api.py", "test_financial_display.py"),
    "tasks": ("test_tasks_api.py", "test_task_*.py", "test_worker_outcome.py"),
    "worker": ("test_task_attempt_lifecycle.py", "test_worker_outcome.py", "test_worker_compute_chain.py"),
    "storage": ("test_storage_contracts.py", "test_objects_api.py"),
    "core": ("test_units.py", "test_stdunits.py", "test_timeaxis.py",
             "test_diagnostics.py", "test_protocol_baseline.py"),
    "api": ("test_api_request_deps.py", "test_protocol_baseline.py"),
    "bootstrap": ("test_bootstrap.py", "test_bootstrap_official_suite.py"),
    "ecosystem": (
        "test_device_prototypes.py",
        "test_ecosystem_detail.py",
        "test_e2_local_ecosystem.py",
        "test_e5a_product_integration.py",
        "test_bootstrap_official_suite.py",
        "test_architecture_gates.py",
        "test_job_runner_stage_orchestration.py",
        "test_mcp_s3.py",
    ),
    "mcp": ("test_mcp_s1.py", "test_mcp_s2.py", "test_mcp_s3.py", "test_architecture_gates.py"),
}
BROWSER_GROUPS = {
    "auth": ("auth-navigation-model.spec.ts", "logout-failure.spec.ts"),
    "admin": ("admin-audit.spec.ts",),
    "project": ("data-project-d3.spec.ts", "project-versions.spec.ts"),
    "package": ("project-import.spec.ts", "project-restore.spec.ts"),
    "config": ("config-revision.spec.ts", "task-selection.spec.ts", "evaluator-bindings.spec.ts"),
    "datasets": ("data-preview-d5.spec.ts", "device-data-upload.spec.ts", DEVICE_DATA),
    "devices": ("device-prototypes-v190.spec.ts", "model-load-state.spec.ts", "e5a-open-ecosystem.spec.ts"),
    "modeling": ("device-prototypes-v190.spec.ts", "model-electricity-carrier.spec.ts"),
    "assembly": ("economic-bindings-issue03.spec.ts", "device-prototypes-v190.spec.ts"),
    "finance": (
        "economic-bindings-issue03.spec.ts", "financial-evaluation.spec.ts",
        "finance-named-amounts-f1.spec.ts", "finance-transactions-f2.spec.ts",
        "finance-comparison-f3.spec.ts",
    ),
    "planning": ("planning-issue05.spec.ts", "result-planning-solution.spec.ts"),
    "computation": ("result-planning-solution.spec.ts",),
    "results": ("result-planning-solution.spec.ts", "result-switch-failure.spec.ts"),
    "tasks": ("task-draft-load.spec.ts", "task-selection.spec.ts", "queued-task-cancel.spec.ts"),
    "worker": ("task-selection.spec.ts", "hourly-steps.spec.ts"),
    "storage": ("project-restore.spec.ts",),
    "core": ("error-envelope.spec.ts",),
    "api": ("error-envelope.spec.ts",),
    "bootstrap": (),
    "ecosystem": ("e5a-open-ecosystem.spec.ts", "device-prototypes-v190.spec.ts"),
    "mcp": ("mcp-settings.spec.ts", "mcp-live-closures.spec.ts"),
    "ui": ("page-loading.spec.ts",),
}

# API and application routes often have a module name rather than their owning
# domain in the path. Map these to the correct bounded test group.
ALIASES = {
    "auth": "auth", "identity": "auth", "csrf": "auth", "limits": "auth",
    "admin": "admin", "audit": "admin", "admin_audit": "admin",
    "project": "project", "projects": "project",
    "project_versions": "project", "project_import": "package",
    "package": "package", "packages": "package", "exports": "package",
    "config": "config", "configuration": "config", "config_revisions": "config",
    "datasets": "datasets", "dataset": "datasets", "objects": "storage",
    "devices": "devices", "customization": "devices",
    "model": "modeling", "modeling": "modeling", "assembly": "assembly",
    "assembly_bindings": "assembly",
    "finance": "finance", "evaluation": "finance", "metrics": "finance",
    "planning": "planning", "computation": "computation",
    "price_series": "datasets",
    "results": "results", "result": "results",
    "tasks": "tasks", "task": "tasks", "worker": "worker",
    "storage": "storage", "core": "core", "bootstrap": "bootstrap",
    "main": "bootstrap", "deployment": "bootstrap", "deps": "api",
    "health": "bootstrap", "validation": "assembly",
    "ecosystem": "ecosystem",
    "mcp": "mcp",
}


# Explicit page-to-E2E contract. Pages have CamelCase names that ALIASES cannot
# classify reliably (EconomicBindingsPage, DataPage, etc.).
PAGE_SPECS = {
    "AdminEcosystemPage.tsx": ("e5a-open-ecosystem.spec.ts",),
    "AdminUsersPage.tsx": ("admin-help-lang.spec.ts",),
    "ArtifactDetailPage.tsx": ("e5a-open-ecosystem.spec.ts", "device-prototypes-v190.spec.ts", "evaluator-bindings.spec.ts"),
    "ConfigPage.tsx": ("config-revision.spec.ts", "e5a-open-ecosystem.spec.ts", "evaluator-bindings.spec.ts"),
    "CustomizationPage.tsx": ("monthly-predefined-role.spec.ts", "device-prototypes-v190.spec.ts", "e5a-open-ecosystem.spec.ts", "evaluator-bindings.spec.ts"),
    "DataPage.tsx": ("data-config-tasks.spec.ts", "data-preview-d5.spec.ts", "device-data-upload.spec.ts"),
    "ExportPage.tsx": ("excel-export-lang.spec.ts", "export-assessment-r7.spec.ts"),
    "FinancePage.tsx": (
        "financial-evaluation.spec.ts", "finance-named-amounts-f1.spec.ts", "economic-bindings-issue03.spec.ts",
    ),
    "HelpPage.tsx": ("admin-help-lang.spec.ts",),
    "LoginPage.tsx": ("auth-navigation-model.spec.ts",),
    "ModelPage.tsx": (
        "monthly-predefined-role.spec.ts",
        "auth-navigation-model.spec.ts",
        "model-load-state.spec.ts",
        "model-edge-highlight.spec.ts",
        "device-prototypes-v190.spec.ts",
        "economic-bindings-issue03.spec.ts",
    ),
    "PlanningPage.tsx": ("planning-issue05.spec.ts",),
    "SystemEquationsEditor.tsx": ("system-equations.spec.ts",),
    "ProjectPage.tsx": ("data-project-d3.spec.ts",),
    "ProjectsPage.tsx": ("data-project-d3.spec.ts",),
    "ResultsPage.tsx": ("result-planning-solution.spec.ts", "e5a-open-ecosystem.spec.ts"),
    "SettingsPage.tsx": ("admin-help-lang.spec.ts", "mcp-settings.spec.ts", "admin-audit.spec.ts"),
    "TasksPage.tsx": ("task-selection.spec.ts", "task-draft-load.spec.ts", "queued-task-cancel.spec.ts"),
    "ValidationPage.tsx": ("evaluation-empty-gate.spec.ts",),
    "VersionsPage.tsx": ("project-versions.spec.ts",),
    "WorkbenchPage.tsx": ("auth-navigation-model.spec.ts", "page-loading.spec.ts"),
    "model/DeviceNode.tsx": ("device-prototypes-v190.spec.ts",),
    "model/canvasModel.ts": ("auth-navigation-model.spec.ts", "device-prototypes-v190.spec.ts"),
    "model/model.css": ("device-prototypes-v190.spec.ts", "model-edge-highlight.spec.ts"),
    "model/text.ts": ("device-prototypes-v190.spec.ts",),
    "uploadHeadScan.ts": ("device-data-upload.spec.ts",),
    "workbench.css": ("page-loading.spec.ts",),
    "workbench.tsx": ("auth-navigation-model.spec.ts", "page-loading.spec.ts"),
}

# Tests that exercise frontend logic without opening Chromium. They run with
# one Docker entrypoint and never duplicate the business assertions in E2E.
FRONTEND_GROUPS = {
    "auth": ("auth_admin_contracts.test.mjs", "error-envelope.test.mjs", "mcp_tokens_contracts.test.mjs"),
    "admin": ("auth_admin_contracts.test.mjs",),
    "project": ("project_draft_commands.test.mjs", "project_versions_mapper.test.mjs"),
    "package": ("export_no_implicit_assessment.test.mjs",),
    "config": ("config_validation_mappers.test.mjs", "e5a_ecosystem_mappers.test.mjs", "parameter_bindings.test.mjs"),
    "datasets": ("dataset-version-mapping.test.mjs", "upload_head_scan.test.mjs"),
    "devices": ("modeling_mappers.test.mjs", "e5a_ecosystem_mappers.test.mjs"),
    "modeling": ("modeling_mappers.test.mjs", "modeling_draft_mapper.test.mjs", "quote_localization.test.mjs"),
    "assembly": ("project_draft_commands.test.mjs",),
    "finance": ("export_no_implicit_assessment.test.mjs", "financial_relations.test.mjs", "tax_routing.test.mjs", "quote_localization.test.mjs"),
    "planning": ("config_validation_mappers.test.mjs",),
    "computation": ("config_validation_mappers.test.mjs",),
    "results": ("result_view_no_synthetic_diagnostics.test.mjs",
                "f4_results_evaluators.test.mjs",
                "hourly_absence.test.mjs", "hourly_consume.test.mjs",
                "task_selection.test.mjs"),
    "tasks": ("tasks_mappers.test.mjs", "task_selection.test.mjs",
              "evidence_collect.test.mjs"),
    "worker": ("tasks_mappers.test.mjs",),
    "storage": ("project_draft_commands.test.mjs",),
    "core": ("error-envelope.test.mjs",),
    "api": ("error-envelope.test.mjs", "auth_admin_contracts.test.mjs"),
    "bootstrap": (),
    "ecosystem": ("e5a_ecosystem_mappers.test.mjs",),
    "mcp": ("mcp_tokens_contracts.test.mjs",),
    "ui": (),
}
PAGE_LOGIC = {
    "AdminEcosystemPage.tsx": ("e5a_ecosystem_mappers.test.mjs",),
    "ArtifactDetailPage.tsx": ("e5a_ecosystem_mappers.test.mjs",),
    "ConfigPage.tsx": ("config_validation_mappers.test.mjs", "e5a_ecosystem_mappers.test.mjs"),
    "CustomizationPage.tsx": ("e5a_ecosystem_mappers.test.mjs",),
    "DataPage.tsx": ("dataset-version-mapping.test.mjs", "upload_head_scan.test.mjs"),
    "FinancePage.tsx": ("tax_routing.test.mjs",),
    "HelpPage.tsx": ("help_markdown.test.mjs",),
    "ModelPage.tsx": ("modeling_mappers.test.mjs", "quote_localization.test.mjs"),
    "ResultsPage.tsx": ("result_view_no_synthetic_diagnostics.test.mjs", "f4_results_evaluators.test.mjs"),
    "TasksPage.tsx": ("tasks_mappers.test.mjs", "task_selection.test.mjs"),
    "VersionsPage.tsx": ("project_versions_mapper.test.mjs",),
    "model/canvasModel.ts": ("modeling_draft_mapper.test.mjs", "project_draft_commands.test.mjs"),
    "uploadHeadScan.ts": ("upload_head_scan.test.mjs",),
}
# All six established @basic cases currently live in these three spec files.
# Execute these alongside (never instead of) any selected domain-specific specs.
BASIC_SPECS = (
    "basic-operations.spec.ts",
    "auth-navigation-model.spec.ts",
    "device-data-upload.spec.ts",
)
HELP_BROWSER = "admin-help-lang.spec.ts"
HELP_LOGIC = "help_markdown.test.mjs"
RELEASE_METADATA = {
    "backend/pyproject.toml", "job_runner/pyproject.toml", "market_gateway/pyproject.toml",
    "market/pyproject.toml", "frontend/package.json",
}
RELEASE_TEST = "tests/official_suite/test_e5b_reference_artifacts.py"

def inventory() -> tuple[set[str], set[str], set[str]]:
    return ({p.name for p in BACKEND_DIR.glob("test_*.py")},
            {p.name for p in E2E_DIR.glob("*.spec.ts")},
            {p.name for p in (ROOT / "frontend/tests").glob("*.test.mjs")})


def expand(group: str, available: set[str]) -> set[str]:
    return {p for pattern in BACKEND_GROUPS[group] for p in available if fnmatch(p, pattern)}


def find_area(path: str, prefix: str) -> str | None:
    relative = path.removeprefix(prefix)
    parts = [p.replace("-", "_").removesuffix(".py").removesuffix(".ts").removesuffix(".tsx").lower()
             for p in relative.split("/")]
    for p in parts:
        if p in ALIASES:
            return ALIASES[p]
    # Page components often use names such as FinancePage.tsx or ResultsPage.tsx.
    for part in reversed(parts):
        for name, area in ALIASES.items():
            if len(name) >= 5 and part.startswith(name):
                return area
    return None


# Scheduling estimates from 40158343340 / 40164581356 completed JUnit plus
# timed-out lane 3's live per-node completion logs. No tests are excluded.
# Unknown file cost remains an estimate, never a claim of measured runtime.
BACKEND_SECONDS = {
    "test_worker_compute_chain.py": 260,
    "test_f4_pipeline_switch.py": 240,
    "test_prediction_capability.py": 150,
    "test_auth_api.py": 51,
    "test_package_configs.py": 45,
    "test_device_prototypes.py": 25,
    "test_project_api.py": 35,
    "test_device_data_upload.py": 33,
    "test_config_revisions.py": 27,
    "test_dataset_api.py": 20,
}
BROWSER_SECONDS = {
    EXTERNAL_DEVICE: 90, DEVICE_DATA: 90,
    "hourly-steps.spec.ts": 345, "task-draft-load.spec.ts": 220,
    "task-selection.spec.ts": 220, "tax-chain.spec.ts": 145,
    "financial-evaluation.spec.ts": 130, "export-assessment-r7.spec.ts": 110,
    "hourly-r3.spec.ts": 110, "result-switch-failure.spec.ts": 80,
    "evidence-r4.spec.ts": 90,
}
# Scheduling estimates from run 49126777339 (PR #137) per-file official_suite logs.
# Keys match the relative paths emitted by pick() ("tests/official_suite/...").
OFFICIAL_SECONDS = {
    "tests/official_suite/test_p1_s3_multiscale.py": 625,
    "tests/official_suite/test_p1_s3_templates.py": 272,
    "tests/official_suite/test_income_annual.py": 178,
    "tests/official_suite/test_demand_envelope.py": 142,
    "tests/official_suite/test_p1_compiler_s1.py": 122,
    "tests/official_suite/test_f3_forward_finance.py": 79,
    "tests/official_suite/test_financial_facts.py": 69,
    "tests/official_suite/test_highs_milp_provider.py": 67,
    "tests/official_suite/test_issue04_d2.py": 57,
    "tests/official_suite/test_computation_chain.py": 55,
    "tests/official_suite/test_vat_monthly.py": 55,
    "tests/official_suite/test_compact_bound_storage.py": 54,
    "tests/official_suite/test_evaluation_cashflow_chain.py": 53,
    "tests/official_suite/test_f2_solver_restoration.py": 50,
    "tests/official_suite/test_step_relations_s2.py": 47,
    "tests/official_suite/test_full_horizon_solve.py": 37,
    "tests/official_suite/test_stage_d_diagnosis.py": 21,
    "tests/official_suite/test_s2_on_demand_mutex_solver.py": 19,
    "tests/official_suite/test_p3_f3_nf_integration.py": 19,
    "tests/official_suite/test_campus_project_chain.py": 16,
    "tests/official_suite/test_s2_generator_mutex_export.py": 16,
    "tests/official_suite/test_npv_objective.py": 16,
    "tests/official_suite/test_e5b_reference_artifacts.py": 15,
    "tests/official_suite/test_p1_s4_sources.py": 14,
    "tests/official_suite/test_battery_planning.py": 13,
}
# P1-S3 tracemalloc/wall resource comparison suites (897s combined) target the
# MILP template compiler and row emitter rather than downstream finance/storage
# modules. Run them on full suite, generator/modeling/core/computation/contract
# changes, or direct edits; skip them on unrelated backend subdomain PRs.
OFFICIAL_BENCHMARK_TESTS = frozenset({
    "tests/official_suite/test_p1_s3_multiscale.py",
    "tests/official_suite/test_p1_s3_templates.py",
})


def balanced_shards(items: set[str], lanes: int, weights: dict[str, int],
                    prefix: str = "", default_weight: int = 25) -> list[dict[str, str | int]]:
    """Stable, lossless longest-processing-time-first file partition."""
    if not items:
        return [{"lane": 1, "tests": ""}]
    groups: list[list[str]] = [[] for _ in range(min(lanes, len(items)))]
    loads = [0] * len(groups)
    for name in sorted(items, key=lambda n: (-weights.get(n, default_weight), n)):
        at = min(range(len(groups)), key=lambda idx: (loads[idx], idx))
        groups[at].append(name)
        loads[at] += weights.get(name, default_weight)
    result = [{"lane": i + 1, "tests": " ".join(prefix + name for name in sorted(group))}
              for i, group in enumerate(groups)]
    assert sorted(file for group in groups for file in group) == sorted(items)
    return result


@cache
def python_imports(directory: Path) -> dict[str, set[str]]:
    """Track imports from pytest modules, including the official stage tests."""
    reverse: dict[str, set[str]] = {}
    for file in directory.rglob("*.py"):
        relative = file.relative_to(directory).as_posix()
        for node in ast.walk(ast.parse(file.read_bytes(), filename=str(file))):
            if isinstance(node, ast.ImportFrom) and node.module:
                reverse.setdefault(node.module.split(".")[-1] + ".py", set()).add(relative)
            elif isinstance(node, ast.Import):
                for name in node.names:
                    reverse.setdefault(name.name.split(".")[-1] + ".py", set()).add(relative)
    return reverse


@cache
def e2e_imports() -> dict[str, set[str]]:
    """Read real relative TS imports, including transitive helpers; fail closed.

    Unknown shared test harness files still select all browser specs. This
    dependency graph is rebuilt from the PR's checked-out files on each run.
    """
    reverse: dict[str, set[str]] = {}
    for file in E2E_DIR.rglob("*.ts"):
        if {"node_modules", "test-results"}.intersection(file.parts):
            continue
        rel = file.relative_to(E2E_DIR).as_posix()
        contents = file.read_text(encoding="utf-8")
        modules = re.findall(r"""(?:\bfrom\s+|\bimport\s*)['"]([.][^'"]+)['"]""",
                             contents)
        for module in modules:
            base = posixpath.normpath(posixpath.join(posixpath.dirname(rel), module))
            for resolved in (base + ".ts", base + ".tsx", base + ".js",
                             base + "/index.ts", base + "/index.tsx", base):
                if (E2E_DIR / resolved).is_file():
                    reverse.setdefault(resolved, set()).add(rel)
                    break
    return reverse


def consumers(target: str, reverse: dict[str, set[str]]) -> set[str]:
    queue = [target]
    reached = {target}
    while queue:
        for parent in reverse.get(queue.pop(), ()):
            if parent in reached:
                continue
            reached.add(parent)
            queue.append(parent)
    return reached


def official_consumers(sources: set[str]) -> set[str]:
    # Official tests import backend helpers via the same PYTHONPATH as test-plugins.sh.
    imports = python_imports(OFFICIAL_DIR)
    return {"tests/official_suite/" + name
            for source in sources
            for name in consumers(source, imports)
            if Path(name).name.startswith("test_") and (OFFICIAL_DIR / name).is_file()}


def pick(changed: list[str], full: bool = False) -> dict[str, str]:
    backend_available, browser_available, frontend_available = inventory()
    backend: set[str] = set()
    browser: set[str] = set()
    frontend: set[str] = set()
    backend_all = full or "__FULL__" in changed
    browser_all = backend_all
    frontend_all = backend_all
    startup = backend_all
    ops = backend_all
    job_runner_run = backend_all
    plugin_files: set[str] = set()
    plugins_run = backend_all
    plugins_core_run = False
    market_run = backend_all
    gateway_run = backend_all

    for path in changed:
        if path == "__FULL__":
            continue
        if path in RELEASE_METADATA:
            plugin_files.add(RELEASE_TEST)
        if path == "backend/pyproject.toml":
            backend.update(("test_mcp_s3.py", "test_market_compat_boundary.py"))
            browser.update(("mcp-settings.spec.ts", "mcp-live-closures.spec.ts"))
            frontend.add(HELP_LOGIC)
        if path in ("backend/iesplan/application/ecosystem/compat.py",
                    "backend/iesplan/application/ecosystem/integration.py"):
            backend.update(("test_market_compat_boundary.py", "test_tasks_api.py", "test_dataset_api.py"))
        if path.startswith("manual/SUMMARY") or path.endswith("/compatibility-and-migration.md"):
            backend.add("test_mcp_s1.py")
            browser.add(HELP_BROWSER)
            frontend.add(HELP_LOGIC)
        if path in ("scripts/pies-ops.sh", "scripts/pies-ops.ps1", ".github/ci/test-ops.sh",
                    ".github/ci/ops_probe.py"):
            ops = startup = True
            continue
        if path in {
            ".github/ci/test-stack.sh", ".github/ci/docker-compose.yml",
            "docker-compose.yml", "backend/iesplan/db.py", "backend/iesplan/application/health.py",
            "backend/iesplan/application/ecosystem/bootstrap_suite.py", "market/pies_market/official_suite.py",
        } or path.startswith("backend/iesplan/migrations/"):
            ops = startup = True
        if path in {"backend/iesplan/application/health.py", "backend/iesplan/api/health.py"}:
            backend.add("test_package_api.py")
        if path == "market/pies_market/official_suite.py":
            backend.add("test_bootstrap_official_suite.py")
        # Exercise the real device ZIP across publication, gateway and installation.
        if path.startswith(("market/artifacts/ies/ies.device.", "market/pies_market/")) or path in (
            "contracts/public_format.py", "contracts/schemas/device-model-1.0.0.schema.json",
            "market_gateway/pies_market_gateway/contracts.py",
        ):
            backend.add("test_ecosystem_detail.py")
        if path.startswith("market/artifacts/ies/") and path.endswith("/plugin/plugin.yaml"):
            browser.add("offline-demo-closure.spec.ts")
        if path == ".github/ci/test-market.sh":
            market_run = True
        elif path == ".github/ci/test-job-runner.sh":
            job_runner_run = True
        elif path == ".github/ci/test-gateway.sh":
            gateway_run = True
        elif path == ".github/ci/test-plugins.sh":
            plugins_run = True
        elif path == ".github/ci/test-backend.sh":
            backend.update((SMOKE_BACKEND, "test_task_retry_pg.py", "test_device_prototypes.py",
                            "test_ecosystem_detail.py"))
        elif path == ".github/ci/test-browser.sh":
            browser.update(("queued-task-cancel.spec.ts", "finance-entry-port.spec.ts", EXTERNAL_DEVICE))
        elif path == ".github/ci/test-frontend-logic.sh":
            frontend_all = True
        elif path.startswith(".github/") and not path.endswith(".md"):
            backend.add(SMOKE_BACKEND)
            browser.add(SMOKE_BROWSER)
            frontend.add("task_selection.test.mjs")
            if path in (".github/workflows/docker-ci.yml", ".github/ci/plan.sh", ".github/ci/select_tests.py"):
                job_runner_run = True
                plugins_run = True
                market_run = True
                gateway_run = True
            if path == ".github/ci/select_tests.py":
                browser.update(BASIC_SPECS)  # exercise all six real @basic cases after selector edits
            # Infrastructure validations are expensive and independent of
            # ordinary selector/frontend-logic changes. Restrict by consumers.
            if path in (".github/workflows/docker-ci.yml",
                        ".github/ci/docker-compose.yml",
                        ".github/ci/start-stack.sh",
                        ".github/ci/test-stack.sh"):
                startup = True
        elif path.startswith(("backend/tests/fixtures/computation_contracts/",
                              "backend/iesplan/computation/samples/")):
            contract = path.split("/")[4]
            backend.update(CONTRACT_TESTS.get(contract, expand("computation", backend_available)))
        elif path.startswith("contracts/schemas/") and path.endswith("-1.0.0.schema.json"):
            contract = Path(path).name.removesuffix("-1.0.0.schema.json")
            backend.update(CONTRACT_TESTS.get(contract, (STAGE_CONTRACT,)))
            backend.add("test_architecture_gates.py")
            if contract == "calculation-config":
                # Only the platform reads this schema. The runner receives stage requests.
                backend.add("test_f4_pipeline_switch.py")
            else:
                plugins_run = market_run = startup = True
                backend.add("test_bootstrap.py")
                if contract != "solver-bundle":
                    gateway_run = True
                if contract == "device-model":
                    browser.update((EXTERNAL_DEVICE, "device-prototypes-v190.spec.ts"))
                elif contract not in CONTRACT_TESTS:
                    job_runner_run = True
        elif path.startswith(("contracts/", "docker/")):
            job_runner_run = True
            plugins_run = True
            market_run = True
            gateway_run = True
            backend.update((SMOKE_BACKEND, "test_bootstrap.py", "test_architecture_gates.py"))
            startup = True
        elif path.startswith("market/tests/official_suite/"):
            if path.rsplit("/", 1)[-1].startswith("test_") and (ROOT / path).is_file():
                plugin_files.update(official_consumers({path.removeprefix("market/tests/official_suite/")}))
            else:
                plugins_run = True
        elif path.startswith("market/"):
            market_run = True
            gateway_run = True
            if path.startswith(("market/artifacts/ies/", "market/official_shared/")):
                plugins_run = True
                backend.update((SMOKE_BACKEND, "test_bootstrap.py", "test_bootstrap_official_suite.py"))
                browser.add(SMOKE_BROWSER)
                startup = True
        elif path.startswith("market_gateway/"):
            gateway_run = True
        elif path.startswith("job_runner/"):
            job_runner_run = True
            backend.update((SMOKE_BACKEND, "test_bootstrap.py", "test_runtime_audit_fixes.py"))
            browser.add(SMOKE_BROWSER)
            startup = True
        elif path in ("docker-compose.yml", "backend/Dockerfile", "backend/pyproject.toml"):
            backend.update((SMOKE_BACKEND, "test_bootstrap.py", "test_bootstrap_official_suite.py"))
            browser.add(SMOKE_BROWSER)
            startup = True
            if path in ("docker-compose.yml", "backend/Dockerfile"):
                job_runner_run = True
                plugins_run = True
        elif path.startswith("backend/tests/"):
            name = path.rsplit("/", 1)[-1]
            if path.endswith(".py") and (BACKEND_DIR / name).is_file() and name != "conftest.py":
                affected = consumers(name, python_imports(BACKEND_DIR))
                selected = affected & backend_available
                if selected and "conftest.py" not in affected:
                    backend.update(selected)
                else:
                    backend_all = True
                if affected & {"stage_testkit.py", "device_testkit.py", "worker_testkit.py"}:
                    plugins_run = True
                else:
                    plugin_files.update(official_consumers(affected))
            elif path.endswith(".py") or "/fixtures" in path:
                if path.endswith(".py"):
                    plugin_files.update(official_consumers({name}))
                backend_all = True
        elif path.startswith("backend/iesplan/migrations/"):
            backend.update(name for name in backend_available if "migration" in name)
            backend.update((
                "test_package_api.py",
                "test_db_immutable_triggers.py",
                "test_e2_local_ecosystem.py",
                "test_finance_slice3_multicurrency.py",
                "test_monthly_daily_prices.py",
            ))
            browser.add(SMOKE_BROWSER)
        elif path.startswith("backend/iesplan/"):
            if path == "backend/iesplan/__init__.py" or path.startswith(
                (
                    "backend/iesplan/core/",
                    "backend/iesplan/computation/",
                    "backend/iesplan/modeling/",
                )
            ):
                plugins_run = True
            elif path.startswith(
                (
                    "backend/iesplan/finance/",
                    "backend/iesplan/assembly/",
                    "backend/iesplan/devices/",
                    "backend/iesplan/results/",
                    "backend/iesplan/storage/",
                    "backend/iesplan/application/packages/",
                    "backend/iesplan/application/worker/",
                )
            ):
                plugins_core_run = True
            if path == "backend/iesplan/db.py":
                # PostgreSQL initialization belongs to the cold-start gate.
                # Keep fast backend contract tests scoped; no 125-file sweep.
                startup = True
                backend.update((SMOKE_BACKEND, "test_bootstrap.py",
                                "test_db_immutable_triggers.py", "test_migration_guards_pg.py"))
                browser.add(SMOKE_BROWSER)
                continue
            if path.startswith("backend/iesplan/bootstrap/"):
                startup = True
            # API/worker boot and configuration can regress cold-start while
            # leaving the schema initializer itself unchanged.
            if (path.startswith("backend/iesplan/worker/")
                    or path in ("backend/iesplan/main.py", "backend/iesplan/config.py")):
                startup = True
            if path.startswith("backend/iesplan/devices/"):
                browser.add(EXTERNAL_DEVICE)
            if path == "backend/iesplan/application/tasks/submissions.py":
                backend.add("test_device_prototypes.py")
            if path == "backend/iesplan/application/projects/versions.py":
                backend.add("test_task_draft_load.py")
                browser.add("task-draft-load.spec.ts")
            if path == "backend/iesplan/application/worker/compute_cases.py":
                backend.update(("test_device_prototypes.py", "test_content_pipeline.py"))
            if path == "backend/iesplan/core/schemas.py":
                backend.update(test for tests in CONTRACT_TESTS.values() for test in tests)
            area = find_area(path, "backend/iesplan/")
            if area is None:
                backend_all = True  # never quietly ignore a new subsystem
                browser.add(SMOKE_BROWSER)
            else:
                backend.update(expand(area, backend_available))
                backend.add(SMOKE_BACKEND)
                browser.update(BROWSER_GROUPS.get(area, ()))
                browser.add(SMOKE_BROWSER)
                frontend.update(FRONTEND_GROUPS.get(area, ()))
        elif path in ("frontend/Dockerfile", "frontend/package.json", "frontend/package-lock.json"):
            browser.update((SMOKE_BROWSER, "page-loading.spec.ts", *BASIC_SPECS))
            frontend_all = True
        elif path.startswith("frontend/public/examples/") and path.endswith(".zip"):
            browser.add("offline-demo-closure.spec.ts")
            if path.endswith(("/campus-heat-pump.zip", "/campus-pv-gas.zip")):
                backend.add("test_device_prototypes.py")
        elif path == "frontend/nginx.conf":
            browser.update((*BASIC_SPECS, "finance-entry-port.spec.ts"))
        elif path == "frontend/scripts/run-logic-tests.mjs":
            frontend_all = True
        elif path.startswith("frontend/tests/") and not path.startswith("frontend/tests/e2e/"):
            name = path.rsplit("/", 1)[-1]
            if name in frontend_available:
                frontend.add(name)
            elif path.endswith(".mjs"):
                frontend_all = True
        elif path.startswith("frontend/tests/e2e/"):
            name = path.rsplit("/", 1)[-1]
            if path == "frontend/tests/e2e/fixtures/session.ts":
                browser.update((SMOKE_BROWSER, *BASIC_SPECS, "error-envelope.spec.ts"))
                continue
            if "device-catalog-external/" in path:
                browser.add(EXTERNAL_DEVICE)
            elif "device-data-external/" in path:
                browser.add(DEVICE_DATA)
            elif name in browser_available:
                browser.add(name)
            elif name == "financial-scaffold.ts" or path.startswith("frontend/tests/e2e/setup/"):
                selected = consumers(path.removeprefix("frontend/tests/e2e/"), e2e_imports()) & browser_available
                if selected:
                    browser.update(selected)
                else:
                    browser_all = True  # no resolvable imports: never silently skip
            elif path.endswith((".ts", ".tsx", ".js", ".json")) and not path.endswith("package-lock.json"):
                browser_all = True  # other/unmapped shared harness stays fail-closed
        elif path.startswith("frontend/src/pages/"):
            page = path.removeprefix("frontend/src/pages/")
            selected = PAGE_SPECS.get(page)
            if selected is None:
                browser_all = True  # unmapped page: avoid false green
            else:
                browser.update((SMOKE_BROWSER, *selected))
                frontend.update(PAGE_LOGIC.get(page, ()))
                if page.endswith(".css") or page in ("workbench.tsx", "WorkbenchPage.tsx"):
                    browser.update(BASIC_SPECS)
        elif path.startswith("frontend/src/"):
            area = find_area(path, "frontend/src/")
            if path == "frontend/src/features/datasets/generatorDag.ts":
                frontend.update(("generator_dag.test.mjs", "parameter_bindings.test.mjs"))
                browser.add("evaluator-bindings.spec.ts")
                backend.add("test_units.py")
            if path == "frontend/src/shared/units.ts":
                backend.add("test_units.py")
            if path == "frontend/src/shared/localizedText.ts":
                frontend.add("f4_results_evaluators.test.mjs")
                browser.update(("e5a-open-ecosystem.spec.ts", "evaluator-bindings.spec.ts"))
            if path in ("frontend/src/shared/yamlDoc.ts",
                        "frontend/src/features/modeling/components/DeviceEconomicsEditor.tsx"):
                frontend.add("v180_device_economics_and_yaml.test.mjs")
                if path.endswith("DeviceEconomicsEditor.tsx"):
                    frontend.add("tax_routing.test.mjs")
                browser.add("economic-bindings-issue03.spec.ts")
            if path in (
                "frontend/src/features/customization/components/DevicePackageWorkbench.tsx",
                "frontend/src/features/customization/mappers.ts",
                "frontend/src/features/modeling/components/DeviceEconomicsEditor.tsx",
            ):
                browser.add("monthly-predefined-role.spec.ts")
            if path.startswith("frontend/src/features/validation/"):
                frontend.add("config_validation_mappers.test.mjs")
            if path.startswith(
                ("frontend/src/shared/http", "frontend/src/features/auth/")
            ):
                browser.update((SMOKE_BROWSER, *BASIC_SPECS, "auth-navigation-model.spec.ts",
                                "config-revision.spec.ts", "error-envelope.spec.ts"))
                frontend.update(("auth_admin_contracts.test.mjs", "error-envelope.test.mjs",
                                 "project_draft_commands.test.mjs"))
            elif path.startswith(("frontend/src/lib/helpMarkdown", "frontend/src/features/admin-help/")):
                browser.update((SMOKE_BROWSER, HELP_BROWSER, *BASIC_SPECS))
                frontend.add(HELP_LOGIC)
            elif path == "frontend/src/application/exportTaskReport.ts":
                browser.update((SMOKE_BROWSER, "export-assessment-r7.spec.ts",
                                "excel-export-lang.spec.ts"))
                frontend.add("export_no_implicit_assessment.test.mjs")
            elif path.startswith(
                (
                    "frontend/src/components/",
                    "frontend/src/shared/",
                    "frontend/src/application/",
                    "frontend/src/i18n/",
                    "frontend/src/App.tsx",
                    "frontend/src/styles.css",
                )
            ):
                browser.update((SMOKE_BROWSER, *BASIC_SPECS))
                if path.startswith("frontend/src/i18n/"):
                    browser.add(HELP_BROWSER)
                    frontend.add(HELP_LOGIC)
            elif area is None and path.startswith("frontend/src/features/"):
                browser_all = True
                frontend_all = True
            else:
                browser.update((SMOKE_BROWSER, *BROWSER_GROUPS[area or "ui"]))
                frontend.update(FRONTEND_GROUPS.get(area or "ui", ()))
        elif path == "frontend/scripts/generate-help.mjs":
            browser.update((SMOKE_BROWSER, HELP_BROWSER))
            frontend.add(HELP_LOGIC)
        elif path == "frontend/scripts/generate-skill.mjs" or path.startswith("skills/"):
            browser.update((SMOKE_BROWSER, "mcp-settings.spec.ts"))
            frontend.add("mcp_tokens_contracts.test.mjs")
        elif path.startswith("frontend/"):
            if path.endswith((".ts", ".tsx", ".js", ".mjs", ".css")):
                browser.update((SMOKE_BROWSER, *BASIC_SPECS))
        elif path.startswith("manual/user-guide/"):
            browser.update((SMOKE_BROWSER, HELP_BROWSER))
            frontend.add(HELP_LOGIC)
        elif path.startswith("manual/") and path.endswith(("/formats/finance-yaml.md",
                                                          "/formats/finance-relations.md",
                                                          "/formats/assembly-yaml.md",
                                                          "/formats/device-model-yaml.md")):
            backend.update((SMOKE_BACKEND, "test_finance_taxrules.py"))
        elif path.startswith(("manual/", "docs/")) or path in (
            "README.md", "README.zh-CN.md", "LICENSE", "AGENTS.md", "CLAUDE.md", ".gitignore", ".dockerignore"
        ):
            pass  # documentation-only changes do not require an app build
        else:
            # New executable top-level area: require a full run rather than falsely green CI.
            backend_all = True
            browser_all = True
            frontend_all = True

    if backend_all:
        backend = set(backend_available)
    if browser_all:
        browser = set(browser_available)
    if frontend_all:
        frontend = set(frontend_available)
    backend &= backend_available
    browser &= browser_available
    frontend &= frontend_available
    if backend and SMOKE_BACKEND not in backend:
        backend.add(SMOKE_BACKEND)
    if browser and SMOKE_BROWSER not in browser:
        browser.add(SMOKE_BROWSER)
    backend_count = (4 if len(backend) >= 16
                     else 2 if len(backend) >= 7 else 1)
    backend_groups = balanced_shards(backend, backend_count, BACKEND_SECONDS, "tests/")
    browser_count = 4 if len(browser) >= 20 else 2 if len(browser) >= 2 else 1
    browser_groups = balanced_shards(browser, browser_count, BROWSER_SECONDS)
    all_official = {p.relative_to(ROOT / "market").as_posix()
                    for p in OFFICIAL_DIR.rglob("test_*.py")}
    if plugins_run:
        plugin_files = all_official
    elif plugins_core_run:
        plugin_files.update(all_official - OFFICIAL_BENCHMARK_TESTS)
    plugin_est = sum(OFFICIAL_SECONDS.get(name, 8) for name in plugin_files)
    plugin_lanes = (4 if len(plugin_files) >= 8 or plugin_est >= 300
                    else 2 if len(plugin_files) >= 2 and plugin_est >= 120 else 1)
    plugin_groups = balanced_shards(plugin_files, plugin_lanes, OFFICIAL_SECONDS, default_weight=8)
    return {
        "backend_run": str(bool(backend)).lower(),
        "backend_tests": " ".join("tests/" + name for name in sorted(backend)),
        "backend_shards": json.dumps(backend_groups, separators=(",", ":")),
        "browser_run": str(bool(browser)).lower(),
        "browser_specs": " ".join(sorted(browser)),
        "browser_shards": json.dumps(browser_groups, separators=(",", ":")),
        "browser_total": str(len(browser_groups)),
        "frontend_run": str(bool(frontend)).lower(),
        "frontend_tests": " ".join(sorted(frontend)),
        "startup_run": str(startup).lower(),
        "ops_run": str(ops).lower(),
        "job_runner_run": str(job_runner_run).lower(),
        "plugins_run": str(bool(plugin_files)).lower(),
        "plugins_tests": " ".join(sorted(plugin_files)),
        "plugins_shards": json.dumps(plugin_groups, separators=(",", ":")),
        "market_run": str(market_run).lower(),
        "gateway_run": str(gateway_run).lower(),
    }


# CI changes are high-impact: verify backend 4-lane, browser 4-lane and all
# real assertions *automatically on the PR* before merge. Ordinary business
# changes still use dependency-based selective testing.
AUTO_FULL_PR_PATHS = frozenset({
    ".github/workflows/docker-ci.yml",
    ".github/ci/select_tests.py",
    ".github/ci/start-stack.sh",
    ".github/ci/plan.sh",
    ".github/ci/test-stack.sh",
    ".github/ci/test-backend.sh",
    ".github/ci/test-browser.sh",
    ".github/ci/docker-compose.yml",
    ".github/ci/docker-compose-cache-read.yml",
    ".github/ci/docker-compose-cache-write.yml",
    "backend/Dockerfile",
    "frontend/Dockerfile",
    "frontend/tests/e2e/Dockerfile",
    "frontend/tests/e2e/playwright.config.ts",
})


def require_full_suite(changed: list[str], event: str, requested: bool = False,
                       pr_action: str = "") -> bool:
    """Full only on explicit dispatch or the first critical CI PR review.

    Subsequent PR synchronizations and every master push run affected tests;
    a prior full-suite attempt remains visible even when failing.
    """
    if requested or "__FULL__" in changed:
        return True
    return (event == "pull_request"
            and pr_action in {"opened", "ready_for_review"}
            and any(path in AUTO_FULL_PR_PATHS for path in changed))


def self_test() -> None:
    # Full regression trigger is automatic; manual dispatch is *optional*.
    assert require_full_suite([".github/ci/select_tests.py"], "pull_request", pr_action="opened")
    assert require_full_suite([".github/workflows/docker-ci.yml"], "pull_request",
                              pr_action="ready_for_review")
    assert require_full_suite(["backend/Dockerfile"], "pull_request", pr_action="opened")
    assert not require_full_suite([".github/ci/select_tests.py"], "pull_request",
                                  pr_action="synchronize")
    assert not require_full_suite(["backend/Dockerfile"], "push")
    assert not require_full_suite([], "schedule")
    assert require_full_suite(["README.md"], "workflow_dispatch", requested=True)
    assert require_full_suite(["__FULL__"], "pull_request")
    assert not require_full_suite(["frontend/tests/e2e/financial-scaffold.ts"], "pull_request")
    assert not require_full_suite(["backend/iesplan/finance/config.py"], "pull_request")
    assert not require_full_suite(["docs/readme.md"], "pull_request")
    assert not require_full_suite(["docs/readme.md"], "workflow_dispatch")
    backend, browser, frontend = inventory()
    full = pick(["__FULL__"])
    official = {f.relative_to(ROOT / "market").as_posix()
                for f in OFFICIAL_DIR.rglob("test_*.py")}
    assert set(full["frontend_tests"].split()) == frontend
    for group, field, expected in (("backend", "backend_tests", {"tests/" + f for f in backend}),
                                   ("browser", "browser_specs", browser),
                                   ("plugins", "plugins_tests", official)):
        files = [path for shard in json.loads(full[group + "_shards"]) for path in shard["tests"].split()]
        assert sorted(files) == sorted(full[field].split()) == sorted(expected)
    for groups, available in ((BACKEND_GROUPS, backend), (BROWSER_GROUPS, browser),
                              (FRONTEND_GROUPS, frontend), (PAGE_SPECS, browser), (PAGE_LOGIC, frontend)):
        for patterns in groups.values():
            for pattern in patterns:
                assert any(fnmatch(item, pattern) for item in available), pattern

    # Check the individual trigger, without a simultaneous test edit masking a miss.
    def check(path: str, *required: str) -> None:
        plan = pick([path])
        selected = {p.removeprefix("tests/") for field in
                    ("backend_tests", "browser_specs", "frontend_tests") for p in plan[field].split()}
        assert set(required) <= selected, (path, set(required) - selected)

    for contract, tests in CONTRACT_TESTS.items():
        check(f"contracts/schemas/{contract}-1.0.0.schema.json", *tests)
    for directory in ("backend/tests/fixtures/computation_contracts",
                      "backend/iesplan/computation/samples"):
        for name in ("calculation-config", "solver-bundle"):
            check(f"{directory}/{name}/valid/sample.json", *CONTRACT_TESTS[name])
    config = pick(["contracts/schemas/calculation-config-1.0.0.schema.json"])
    assert config["market_run"] == config["gateway_run"] == config["job_runner_run"] == "false"
    assert pick(["contracts/schemas/solver-bundle-1.0.0.schema.json"])["market_run"] == "true"
    check("backend/iesplan/application/tasks/submissions.py", "test_task_config_revision.py",
          "test_device_prototypes.py")
    check("backend/iesplan/application/projects/versions.py", "test_task_draft_load.py",
          "task-draft-load.spec.ts")
    check("backend/iesplan/application/worker/compute_cases.py", "test_device_prototypes.py",
          "test_content_pipeline.py")
    check("backend/tests/stage_testkit.py", "test_worker_compute_chain.py", "test_tasks_api.py")
    check("backend/tests/task_testkit.py", "test_tasks_api.py", "test_task_transactions.py")
    assert {"tests/official_suite/test_full_horizon_solve.py",
            "tests/official_suite/test_evaluation_cashflow_chain.py"} <= set(
        pick(["backend/tests/task_testkit.py"])["plugins_tests"].split())
    check("backend/tests/economics_cases.py", "test_device_economics_inputs.py")
    assert "tests/official_suite/test_f3_forward_finance.py" in (
        pick(["backend/tests/economics_cases.py"])["plugins_tests"].split())
    check("backend/tests/test_package_configs.py", "test_package_import_pg.py")
    check("backend/iesplan/api/ecosystem.py", "test_device_prototypes.py", "device-prototypes-v190.spec.ts")
    check("backend/iesplan/application/projects/lifecycle.py", "test_device_prototypes.py")
    check("backend/iesplan/tasks/persistence.py", "test_task_transactions.py", "test_task_retry_pg.py",
          "queued-task-cancel.spec.ts")
    for path in ("scripts/pies-ops.sh", "scripts/pies-ops.ps1", ".github/ci/test-ops.sh",
                 ".github/ci/ops_probe.py", "backend/iesplan/migrations/runner.py",
                 "backend/iesplan/migrations/registry.py",
                 "backend/iesplan/migrations/releases/next_release.py",
                 "backend/iesplan/application/ecosystem/bootstrap_suite.py",
                 "market/pies_market/official_suite.py"):
        plan = pick([path])
        assert plan["startup_run"] == plan["ops_run"] == "true", path
    assert full["ops_run"] == "true"
    assert pick(["scripts/pies-ops.sh"])["browser_run"] == "false"
    assert pick(["backend/iesplan/main.py"])["ops_run"] == "false"
    for mig_path in (
        "backend/iesplan/migrations/runner.py",
        "backend/iesplan/migrations/registry.py",
        "backend/iesplan/migrations/guards.py",
        "backend/iesplan/migrations/__main__.py",
        "backend/iesplan/migrations/releases/next_release.py",
    ):
        check(
            mig_path,
            "test_migration_guards_pg.py",
            "test_release_migrations_pg.py",
            "test_package_api.py",
        )
    check("backend/iesplan/application/health.py", "test_package_api.py")
    check("backend/iesplan/application/ecosystem/bootstrap_suite.py",
          "test_ecosystem_detail.py", "test_bootstrap_official_suite.py")
    check("backend/iesplan/finance/triplet.py", "test_finance_taxrules.py",
          "test_device_economics_inputs.py")
    check("backend/iesplan/worker/scheduler.py", "test_task_attempt_lifecycle.py")
    check("backend/iesplan/computation/stage_inputs.py", "test_device_prototypes.py", STAGE_CONTRACT)
    check("frontend/public/examples/campus-heat-pump.zip", "offline-demo-closure.spec.ts",
          "test_device_prototypes.py")
    check("frontend/public/examples/campus-pv-gas.zip", "offline-demo-closure.spec.ts",
          "test_device_prototypes.py")
    check("contracts/public_format.py", "test_ecosystem_detail.py")
    check("market/artifacts/ies/ies.generator.sample/1.0.0/plugin/plugin.yaml", "offline-demo-closure.spec.ts")
    check("frontend/src/pages/TasksPage.tsx", "queued-task-cancel.spec.ts")
    check("frontend/src/pages/model/canvasModel.ts", "modeling_draft_mapper.test.mjs",
          "project_draft_commands.test.mjs")
    check("frontend/src/features/validation/index.ts", "config_validation_mappers.test.mjs")
    check("frontend/src/features/config/parameterBindings.ts", "parameter_bindings.test.mjs", "evaluator-bindings.spec.ts")
    check("frontend/src/features/datasets/generatorDag.ts", "generator_dag.test.mjs", "parameter_bindings.test.mjs", "test_units.py")
    check("frontend/src/shared/units.ts", "test_units.py")
    check("frontend/src/shared/localizedText.ts", "f4_results_evaluators.test.mjs", "e5a-open-ecosystem.spec.ts")
    check("frontend/src/pages/ModelPage.tsx", "device-prototypes-v190.spec.ts", "economic-bindings-issue03.spec.ts", "quote_localization.test.mjs")
    check("frontend/src/features/modeling/components/DeviceEconomicsEditor.tsx",
          "v180_device_economics_and_yaml.test.mjs", "tax_routing.test.mjs", "economic-bindings-issue03.spec.ts")
    for monthly_path in (
        "frontend/src/pages/ModelPage.tsx",
        "frontend/src/pages/CustomizationPage.tsx",
        "frontend/src/features/customization/components/DevicePackageWorkbench.tsx",
        "frontend/src/features/customization/mappers.ts",
        "frontend/src/features/modeling/components/DeviceEconomicsEditor.tsx",
    ):
        check(monthly_path, "monthly-predefined-role.spec.ts")
    check("frontend/src/features/finance/taxRouting.ts", "tax_routing.test.mjs")
    check("frontend/src/pages/FinancePage.tsx", "tax_routing.test.mjs", "economic-bindings-issue03.spec.ts")
    check("frontend/src/shared/yamlDoc.ts", "v180_device_economics_and_yaml.test.mjs")
    check("frontend/nginx.conf", "finance-entry-port.spec.ts")
    check("frontend/tests/e2e/device-data-external/electric_load_repeat_24h.csv", DEVICE_DATA)
    check("frontend/tests/e2e/device-catalog-external/constant_load.yaml", EXTERNAL_DEVICE)
    check("frontend/tests/e2e/setup/devices.ts", "financial-evaluation.spec.ts", DEVICE_DATA)
    check("frontend/tests/e2e/financial-scaffold.ts", "financial-evaluation.spec.ts", "tax-chain.spec.ts")
    assert "project-clone.spec.ts" not in pick(["frontend/tests/e2e/financial-scaffold.ts"])["browser_specs"]
    assert set(pick(["frontend/src/pages/UnknownPage.tsx"])["browser_specs"].split()) == browser
    assert set(pick(["backend/iesplan/unknown/module.py"])["backend_tests"].split()) == {
        "tests/" + name for name in backend}
    for path in ("backend/iesplan/db.py", ".github/ci/start-stack.sh", "backend/iesplan/main.py"):
        assert pick([path])["startup_run"] == "true"
    check("backend/iesplan/db.py", "test_db_immutable_triggers.py")
    check("frontend/src/styles.css", *BASIC_SPECS)
    check("frontend/src/shared/http.ts", "auth_admin_contracts.test.mjs", "error-envelope.spec.ts")
    check("frontend/src/application/exportTaskReport.ts", "export_no_implicit_assessment.test.mjs")
    check("frontend/scripts/generate-help.mjs", HELP_BROWSER, HELP_LOGIC)
    for path in RELEASE_METADATA:
        assert RELEASE_TEST in pick([path])["plugins_tests"].split(), path
    check("backend/pyproject.toml", "test_mcp_s3.py", "mcp-settings.spec.ts", HELP_LOGIC)
    check("backend/iesplan/application/ecosystem/compat.py",
          "test_market_compat_boundary.py", "test_tasks_api.py", "test_dataset_api.py")
    for path in ("manual/SUMMARY.en-US.md", "manual/developer-guide/zh-CN/compatibility-and-migration.md"):
        check(path, "test_mcp_s1.py", HELP_BROWSER, HELP_LOGIC)
    check("frontend/src/pages/DataPage.tsx", "data-config-tasks.spec.ts", "device-data-upload.spec.ts")
    check("frontend/src/features/finance/api.ts", "economic-bindings-issue03.spec.ts")
    check("backend/iesplan/api/mcp.py", "test_mcp_s3.py", "mcp-live-closures.spec.ts")
    for path in ("docs/reviews/notes.md", "README.md", "README.zh-CN.md"):
        assert not any(v == "true" for k, v in pick([path]).items() if k.endswith("_run"))
    solo = pick(["market/tests/official_suite/test_campus_project_chain.py"])
    assert solo["market_run"] == solo["gateway_run"] == "false"
    assert json.loads(solo["plugins_shards"])[0]["tests"] == "tests/official_suite/test_campus_project_chain.py"
    assert len(json.loads(solo["plugins_shards"])) == 1
    full_plugin_shards = json.loads(full["plugins_shards"])
    assert len(full_plugin_shards) == 4
    multiscale_shards = [s for s in full_plugin_shards if "test_p1_s3_multiscale.py" in s["tests"]]
    assert len(multiscale_shards) == 1 and multiscale_shards[0]["tests"] == "tests/official_suite/test_p1_s3_multiscale.py"
    finance_plan = pick(["backend/iesplan/finance/triplet.py"])
    finance_plugins = set(finance_plan["plugins_tests"].split())
    assert finance_plugins == official - OFFICIAL_BENCHMARK_TESTS
    assert set(pick(["backend/iesplan/modeling/compiler.py"])["plugins_tests"].split()) == official
    assert "tests/official_suite/test_p1_s3_multiscale.py" in (
        pick(["market/tests/official_suite/test_p1_s3_multiscale.py"])["plugins_tests"].split()
    )
    assert pick(["market_gateway/pyproject.toml"])["gateway_run"] == "true"
    assert pick(["job_runner/Dockerfile"])["job_runner_run"] == "true"
    assert pick(["market/artifacts/ies/example/plugin.py"])["plugins_run"] == "true"
    print("Selector self-test passed")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--changed", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--full", choices=("true", "false"), default="false")
    parser.add_argument("--event",
                        choices=("pull_request", "push", "workflow_dispatch"),
                        default="pull_request")
    parser.add_argument("--pr-action", default="")
    args = parser.parse_args()
    if args.self_test:
        self_test()
        return
    if not args.changed or not args.output:
        parser.error("--changed and --output are required")
    paths = [part.decode("utf-8") for part in args.changed.read_bytes().split(b"\0") if part]
    full = require_full_suite(paths, args.event, requested=args.full == "true",
                              pr_action=args.pr_action)
    result = pick(paths, full=full)
    result["full_suite"] = str(full).lower()
    args.output.write_text("".join(f"{key}={value}\n" for key, value in result.items()), encoding="utf-8")
    print("Changed paths:", paths)
    print("CI event:", args.event, "automatic full suite:", full)
    print("Selected:", {k: len(v.split()) for k, v in result.items() if k.endswith(("_tests", "_specs"))})


if __name__ == "__main__":
    main()
