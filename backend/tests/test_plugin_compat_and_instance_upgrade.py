"""Tests for two-layer plugin compatibility and three-entry instance upgrades.

Covers:
1. Layer 1 (Platform <-> Plugin): sub-contract handshake (`compat.py`), plugin
   manifest `migration` validation (`plugins.py`), and health reporting
   (`official_suite_status`).
2. Layer 2 (Plugin <-> Project Instance): 3-state assessment, `CalculationConfig`
   revision append, `data_generator` recipe upgrade, container-isolated migration
   script execution (success, failure, invalid output).
3. Entry 1: `upgrade_all_projects_for_official_plugins` and `bootstrap_official_suite`
   upgrading official plugins first then migrating `active` + `archived` projects
   (skipping `deleted` and non-official plugins).
4. Entry 2: `GET /api/projects/{id}/plugin-compatibility` &
   `POST /api/projects/{id}/plugin-compatibility/upgrade` API and authorization.
5. Entry 3: `POST /api/projects/import/{proposal_id}/confirm` auto-upgrading
   official plugin instances and returning non-official items in `pending_items`.
"""

from __future__ import annotations

import io
import json
import os
import zipfile
from collections.abc import Callable, Iterator, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

os.environ.setdefault("PIES_DB_URL", "sqlite+pysqlite://")
os.environ.setdefault("PIES_QUEUE", "memory")

import pytest  # noqa: E402
from auth_helpers import login_headers, make_user  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, select  # noqa: E402
from sqlalchemy.engine import Engine  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

import iesplan.audit.persistence  # noqa: F401, E402
import iesplan.configuration.persistence  # noqa: F401, E402
import iesplan.dataset.persistence  # noqa: F401, E402
import iesplan.ecosystem.persistence  # noqa: F401, E402
import iesplan.identity.persistence  # noqa: F401, E402
import iesplan.package.persistence  # noqa: F401, E402
import iesplan.project.persistence  # noqa: F401, E402
import iesplan.results.persistence  # noqa: F401, E402
import iesplan.storage.persistence  # noqa: F401, E402
import iesplan.tasks.persistence  # noqa: F401, E402
from iesplan import configuration as configuration_domain  # noqa: E402
from iesplan import dataset as dataset_domain  # noqa: E402
from iesplan import ecosystem as ecosystem_domain  # noqa: E402
from iesplan import project as project_domain  # noqa: E402
from iesplan.api import exports as exports_api  # noqa: E402
from iesplan.api import projects as projects_api  # noqa: E402
from iesplan.api.deps import get_request_db  # noqa: E402
from iesplan.application import ecosystem as ecosystem_app  # noqa: E402
from iesplan.application import identity as identity_app  # noqa: E402
from iesplan.application import projects as project_ops  # noqa: E402
from iesplan.application.ecosystem import compat as compat_mod  # noqa: E402
from iesplan.application.ecosystem import instance_upgrades as upgrade_mod  # noqa: E402
from iesplan.application.ecosystem.bootstrap_suite import (  # noqa: E402
    bootstrap_official_suite,
    official_suite_status,
)
from iesplan.application.ecosystem.plugins import (  # noqa: E402
    inspect_plugin_zip,
    validate_plugin_package_case,
)
from iesplan.audit.persistence import AuditLog  # noqa: E402
from iesplan.computation.runtime.job_runner_client import (  # noqa: E402
    CleanupStageResult,
    StageInspection,
    StartStageSpec,
)
from iesplan.config import settings as app_settings  # noqa: E402
from iesplan.db import Base  # noqa: E402
from iesplan.ecosystem import EcosystemValidationError  # noqa: E402
from iesplan.main import create_app  # noqa: E402
from iesplan.storage import put_object  # noqa: E402
from iesplan.storage import service as storage_service  # noqa: E402
from iesplan.storage.adapters.filesystem import FileSystemBlobStore  # noqa: E402


@pytest.fixture(scope="module")
def engine() -> Iterator[Engine]:
    eng = create_engine(
        "sqlite+pysqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(eng)
    yield eng
    eng.dispose()


@pytest.fixture(autouse=True)
def _clean_state(
    engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    monkeypatch.setattr(app_settings, "data_dir", tmp_path / "data")
    monkeypatch.setattr(app_settings, "stage_root", tmp_path / "stages")
    storage_service._blob_store = FileSystemBlobStore()
    yield
    with engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            conn.execute(table.delete())


@pytest.fixture()
def db(engine: Engine) -> Iterator[Session]:
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with factory() as session:
        yield session


@pytest.fixture()
def client(db: Session) -> Iterator[TestClient]:
    app = create_app()
    app.include_router(projects_api.router)
    app.include_router(exports_api.router)

    def _override_db() -> Iterator[Session]:
        yield db

    app.dependency_overrides[get_request_db] = _override_db
    with TestClient(app, raise_server_exceptions=False) as tc:
        yield tc


def _zip_files(files: Mapping[str, str | bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for path, content in files.items():
            zf.writestr(path, content.encode("utf-8") if isinstance(content, str) else content)
    return buf.getvalue()


def _base_manifest_yaml(
    *,
    plugin_id: str = "acme.algorithm.demo",
    version: str = "2.0.0",
    kind: str = "algorithm",
    pies: str = ">=2.0.0,<3.0.0",
    consumes: list[str] | None = None,
    produces: list[str] | None = None,
    migration_block: list[str] | None = None,
) -> str:
    consumes = consumes or ["ies.stage-input@1.0.0"]
    produces = produces or ["ies.engineering-solution@1.0.0"]
    lines = [
        "schema: ies.algorithm-plugin",
        'schema_version: "1.0.0"',
        f"plugin_id: {plugin_id}",
        f'version: "{version}"',
        f"kind: {kind}",
        "name:",
        f'  zh_cn: "{plugin_id}"',
        f'  en_us: "{plugin_id}"',
        'description: "Demo plugin"',
        'license: "MPL-2.0"',
        "compatibility:",
        f'  pies: "{pies}"',
        "consumes:",
        *[f"  - {c}" for c in consumes],
        "produces:",
        *[f"  - {p}" for p in produces],
    ]
    if kind in ("algorithm", "generator"):
        lines.extend(
            [
                "modes:",
                "  - planning",
                "precisions:",
                "  - medium",
                "outputs:",
                "  - solution",
            ]
        )
    elif kind == "evaluator":
        lines.extend(["outputs:", "  - metrics"])
    lines.extend(
        [
            "runtime:",
            "  entrypoint:",
            "    - python3",
            "    - main.py",
            "parameters_schema:",
            "  type: object",
            "  additionalProperties: false",
            "  properties: {}",
            "resources:",
            "  default:",
            "    cpu: 1",
            "    memory_mb: 512",
            "    timeout_seconds: 60",
            "    process_limit: 32",
            "  maximum:",
            "    cpu: 2",
            "    memory_mb: 1024",
            "    timeout_seconds: 120",
            "    process_limit: 64",
        ]
    )
    if migration_block:
        lines.extend(migration_block)
    return "\n".join(lines) + "\n"


def _seed_plugin(
    db: Session,
    *,
    kind: str,
    stable_id: str,
    version: str,
    users: list[Any] | None = None,
    approval_status: str = "approved",
    install_status: str = "ready",
    pies: str = ">=2.0.0,<3.0.0",
    consumes: list[str] | None = None,
    produces: list[str] | None = None,
    parameters_schema: dict[str, Any] | None = None,
    migration: dict[str, Any] | None = None,
    output_contract: dict[str, Any] | None = None,
    modes: list[str] | None = None,
    precisions: list[str] | None = None,
    outputs: list[str] | None = None,
    source_origin: str = "local_upload",
    enabled: bool = True,
) -> ecosystem_domain.LocalArtifactRecord:
    uploader_id = users[0].id if users else 1
    default_contracts: dict[str, tuple[list[str], list[str]]] = {
        "generator": (["ies.stage-input@1.0.0"], ["ies.solver-bundle.mps@1.0.0"]),
        "solver": (["ies.solver-bundle.mps@1.0.0"], ["ies.primal-solution@1.0.0"]),
        "algorithm": (["ies.stage-input@1.0.0"], ["ies.engineering-solution@1.0.0"]),
        "evaluator": (["ies.engineering-solution@1.0.0"], ["ies.evaluation-report@1.0.0"]),
        "data_generator": (["ies.data-generator-input@1.0.0"], ["ies.device-data@1.0.0"]),
    }
    def_c, def_p = default_contracts[kind]
    meta: dict[str, Any] = {
        "schema": "ies.algorithm-plugin",
        "schema_version": "1.0.0",
        "plugin_id": stable_id,
        "version": version,
        "kind": kind,
        "compatibility": {"pies": pies},
        "consumes": consumes if consumes is not None else def_c,
        "produces": produces if produces is not None else def_p,
        "entrypoint": ["python3", "main.py"],
        "parameters_schema": parameters_schema
        or {"type": "object", "properties": {}, "additionalProperties": False},
    }
    if migration is not None:
        meta["migration"] = migration
    if output_contract is not None:
        meta["output_contract"] = output_contract
    if modes is not None:
        meta["modes"] = modes
    elif kind in ("generator", "algorithm"):
        meta["modes"] = ["planning"]
    if precisions is not None:
        meta["precisions"] = precisions
    elif kind in ("generator", "algorithm"):
        meta["precisions"] = ["low", "medium", "high"]
    if outputs is not None:
        meta["outputs"] = outputs
    elif kind in ("generator", "algorithm", "evaluator"):
        meta["outputs"] = ["solution", "metrics"]

    stored = put_object(
        db,
        json.dumps({"id": stable_id, "v": version}).encode("utf-8"),
        "application/zip",
        "ecosystem_plugin_archive",
    )
    existing = ecosystem_domain.get_artifact_by_stable_id(db, kind, stable_id)
    if existing is not None:
        rec = ecosystem_domain.update_artifact(
            db,
            existing.id,
            version=version,
            source_origin=source_origin,
            approval_status=approval_status,
            install_status=install_status,
            object_id=stored.oid,
            image_ref=f"pies-plugin/{stable_id}:{version}",
            metadata_json=meta,
        )
        assert rec is not None
    else:
        rec = ecosystem_domain.create_artifact(
            db,
            kind=kind,
            stable_id=stable_id,
            version=version,
            source_origin=source_origin,
            approval_status=approval_status,
            install_status=install_status,
            uploaded_by=uploader_id,
            approved_by=uploader_id if approval_status == "approved" else None,
            approved_at=datetime.now(UTC) if approval_status == "approved" else None,
            object_id=stored.oid,
            metadata_json=meta,
        )
        rec = ecosystem_domain.update_artifact(
            db, rec.id, image_ref=f"pies-plugin/{stable_id}:{version}"
        )
        assert rec is not None

    for user in users or ():
        ecosystem_domain.upsert_member_install(db, user_id=user.id, artifact=rec, enabled=enabled)
    db.commit()
    return rec


def _make_project(db: Session, owner: Any, name: str = "兼容测试项目") -> project_domain.ProjectRecord:
    return project_ops.create_project(
        db,
        owner,
        name=name,
        baseline_resolution="1h",
        baseline_start_year=2026,
        baseline_operation_years=1,
        baseline_scenario_mode="single",
    )


def _stepped_calc_content(
    *,
    generator: str = "ies.generator.highs_milp@1.3.1",
    solver: str = "ies.solver.highs@1.16.1",
    evaluators: list[dict[str, Any]] | None = None,
    options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "schema": "ies.calculation-config",
        "schema_version": "1.0.0",
        "mode": "planning",
        "precision": "medium",
        "generator": generator,
        "solver": solver,
        "algorithm": None,
        "evaluators": evaluators or [],
        "time_limit_seconds": 600,
        "options": options or {},
        "seed": 42,
        "outputs": ["solution", "metrics"],
    }


class _FakeMigrationRunner:
    """Fake JobRunnerClient mimicking real Docker StageInspection status='exited'."""

    def __init__(
        self,
        stage_root: Path,
        handler: Callable[[Path, Path, StartStageSpec], int],
    ) -> None:
        self.stage_root = stage_root
        self.handler = handler
        self.started_specs: list[StartStageSpec] = []
        self.cleaned_ids: list[str] = []
        self._exit_codes: dict[str, int] = {}

    def start_stage(self, spec: StartStageSpec) -> StageInspection:
        self.started_specs.append(spec)
        exec_id = spec.stage_execution_id or "migrate-unknown"
        work_dir = self.stage_root / exec_id
        exit_code = self.handler(work_dir / "in", work_dir / "out", spec)
        self._exit_codes[exec_id] = exit_code
        return self._make_inspection(exec_id, running=False, status="exited", exit_code=exit_code)

    def inspect_stage(self, exec_id: str) -> StageInspection:
        exit_code = self._exit_codes[exec_id]
        return self._make_inspection(exec_id, running=False, status="exited", exit_code=exit_code)

    def stop_stage(self, exec_id: str, *, grace_seconds: int, reason: str = "cancelled") -> StageInspection:
        return self._make_inspection(exec_id, running=False, status="exited", exit_code=137)

    def cleanup_stage(self, exec_id: str, *, force: bool = False) -> CleanupStageResult:
        self.cleaned_ids.append(exec_id)
        return CleanupStageResult(
            stage_execution_id=exec_id,
            status="cleaned",
            container_removed=True,
            workspace_removed=True,
        )

    @staticmethod
    def _make_inspection(
        exec_id: str, *, running: bool, status: str, exit_code: int | None
    ) -> StageInspection:
        return StageInspection(
            stage_execution_id=exec_id,
            attempt_id="migrate-attempt",
            stage_id="migrate-stage",
            container_id=f"cid-{exec_id}",
            container_name=f"pies-stage-{exec_id}",
            image="pies-plugin/test:2.0.0",
            workspace_rel=exec_id,
            status=status,
            running=running,
            exit_code=exit_code,
            termination_reason="normal" if exit_code == 0 else "failed",
            started_at="2026-01-01T00:00:00Z",
            finished_at="2026-01-01T00:00:01Z",
            resources={},
            iterations={},
            output_files=(),
        )


# ---------------------------------------------------------------------------
# Layer 1: Platform <-> Plugin sub-contract compatibility & manifest migration
# ---------------------------------------------------------------------------


def test_layer1_compat_helpers_and_deprecated_wrapper(monkeypatch: pytest.MonkeyPatch) -> None:
    assert "1.0.0" in compat_mod.SUPPORTED_PLUGIN_MANIFEST_VERSIONS
    assert "ies.stage-input" in compat_mod.SUPPORTED_STAGE_CONTRACTS
    assert compat_mod.compare_semver("1.2.0", "1.10.0") == -1
    assert compat_mod.compare_semver("2.0.0", "2.0.0") == 0
    assert compat_mod.compare_semver("2.1.0", "2.0.9") == 1
    assert compat_mod.version_matches_constraint("1.5.0", ">=1.0.0,<2.0.0") is True
    assert compat_mod.version_matches_constraint("2.0.0", ">=1.0.0,<2.0.0") is False

    # Native sub-contracts pass without deprecated wrapper
    assert (
        compat_mod.check_plugin_contracts_compatibility(
            consumes=["ies.stage-input@1.0.0"],
            produces=["ies.engineering-solution@1.0.0"],
            schema_version="1.0.0",
        )
        is False
    )

    # Deprecated wrapper version is accepted and flagged via_deprecated_wrapper=True
    patched = dict(compat_mod.SUPPORTED_STAGE_CONTRACTS)
    patched["ies.stage-input"] = compat_mod.SubContractSupport(
        native=frozenset({"2.0.0"}),
        deprecated=frozenset({"1.0.0"}),
    )
    monkeypatch.setattr(compat_mod, "SUPPORTED_STAGE_CONTRACTS", patched)
    assert (
        compat_mod.check_plugin_contracts_compatibility(
            consumes=["ies.stage-input@1.0.0"],
            produces=["ies.engineering-solution@1.0.0"],
        )
        is True
    )

    # Unsupported manifest schema_version or sub-contract version raises ECO-COMPAT-001
    with pytest.raises(EcosystemValidationError) as exc_manifest:
        compat_mod.check_plugin_contracts_compatibility(
            consumes=["ies.stage-input@2.0.0"],
            produces=["ies.engineering-solution@1.0.0"],
            schema_version="9.0.0",
        )
    assert exc_manifest.value.code == "ECO-COMPAT-001"

    with pytest.raises(EcosystemValidationError) as exc_sub:
        compat_mod.check_plugin_contracts_compatibility(
            consumes=["ies.stage-input@3.0.0"],
            produces=["ies.engineering-solution@1.0.0"],
        )
    assert exc_sub.value.code == "ECO-COMPAT-001"
    assert exc_sub.value.params["unsupported_contracts"] == ["ies.stage-input@3.0.0"]


def test_layer1_custom_namespace_generator_solver_bundle_contract_allowed() -> None:
    """Custom vendor-namespaced intermediate generator<->solver bundle contracts stay valid."""
    gen_zip = _zip_files(
        {
            "plugin.yaml": _base_manifest_yaml(
                plugin_id="acme.generator.custom_lp",
                version="1.0.0",
                kind="generator",
                consumes=["ies.stage-input@1.0.0"],
                produces=["acme.solver-bundle.custom@1.0.0"],
            ),
            "main.py": "print('ok')\n",
        }
    )
    sol_zip = _zip_files(
        {
            "plugin.yaml": _base_manifest_yaml(
                plugin_id="acme.solver.custom_lp",
                version="1.0.0",
                kind="solver",
                consumes=["acme.solver-bundle.custom@1.0.0"],
                produces=["ies.primal-solution@1.0.0"],
            ),
            "main.py": "print('ok')\n",
        }
    )
    assert validate_plugin_package_case(zip_bytes=gen_zip)["valid"] is True
    assert validate_plugin_package_case(zip_bytes=sol_zip)["valid"] is True


def test_layer1_manifest_validation_subcontracts_migration_and_health(db: Session) -> None:
    # 1. Unsupported sub-contract version rejected at package validation
    bad_contract_zip = _zip_files(
        {
            "plugin.yaml": _base_manifest_yaml(
                plugin_id="acme.solver.future_bundle",
                version="1.0.0",
                kind="solver",
                consumes=["ies.solver-bundle.mps@9.0.0"],
                produces=["ies.primal-solution@1.0.0"],
            ),
            "main.py": "print('ok')\n",
        }
    )
    bad_res = validate_plugin_package_case(zip_bytes=bad_contract_zip)
    assert bad_res["valid"] is False
    assert bad_res["diagnostics"][0]["code"] == "ECO-COMPAT-001"

    # 2. migration referencing missing script rejected
    for script in ("migrate.py", "/plugin/missing.py", "missing.js", "migrate"):
        missing_mig_zip = _zip_files(
            {
                "plugin.yaml": _base_manifest_yaml(
                    migration_block=[
                        "migration:",
                        f"  entrypoint: [python3, {script}]",
                        '  from_versions: ">=1.0.0,<2.0.0"',
                    ]
                ),
                "main.py": "print('ok')\n",
            }
        )
        assert validate_plugin_package_case(zip_bytes=missing_mig_zip)["valid"] is False, script

    # 3. migration with invalid from_versions SemVer constraint rejected
    bad_ver_mig_zip = _zip_files(
        {
            "plugin.yaml": _base_manifest_yaml(
                migration_block=[
                    "migration:",
                    "  entrypoint:",
                    "    - python3",
                    "    - migrate.py",
                    '  from_versions: "not-a-semver"',
                ]
            ),
            "main.py": "print('ok')\n",
            "migrate.py": "print('ok')\n",
        }
    )
    assert validate_plugin_package_case(zip_bytes=bad_ver_mig_zip)["valid"] is False

    # 4. Valid migration manifest passes and extracts migration metadata
    good_mig_zip = _zip_files(
        {
            "plugin.yaml": _base_manifest_yaml(
                migration_block=[
                    "migration:",
                    "  entrypoint:",
                    "    - python3",
                    "    - migrate.py",
                    '  from_versions: ">=1.0.0,<2.0.0"',
                ]
            ),
            "main.py": "print('ok')\n",
            "migrate.py": "print('ok')\n",
        }
    )
    manifest, _, _ = inspect_plugin_zip(good_mig_zip)
    assert manifest["migration"] == {
        "entrypoint": ["python3", "migrate.py"],
        "from_versions": ">=1.0.0,<2.0.0",
    }

    # 5. official_suite_status reports both compatibility.pies and sub-contract mismatches
    admin = make_user(db, "health_admin", role="admin")
    _seed_plugin(
        db,
        kind="solver",
        stable_id="acme.solver.old_pies",
        version="1.0.0",
        users=[admin],
        pies="<1.0.0",
    )
    _seed_plugin(
        db,
        kind="solver",
        stable_id="acme.solver.bad_contract",
        version="1.0.0",
        users=[admin],
        consumes=["ies.solver-bundle.mps@9.0.0"],
    )
    status = official_suite_status(db, None)
    by_id = {entry["id"]: entry for entry in status["incompatible_artifacts"]}
    assert set(by_id) == {"acme.solver.old_pies", "acme.solver.bad_contract"}
    assert by_id["acme.solver.old_pies"]["required_pies"] == "<1.0.0"
    assert by_id["acme.solver.old_pies"]["reason"]
    assert by_id["acme.solver.bad_contract"]["unsupported_contracts"] == [
        "ies.solver-bundle.mps@9.0.0"
    ]
    assert by_id["acme.solver.bad_contract"]["reason"]


# ---------------------------------------------------------------------------
# Layer 2: Plugin <-> Instance 3-state assessment & upgrade engine
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("missing_evaluator", [False, True])
def test_layer2_rejects_incompatible_bundle_before_revision(db: Session, missing_evaluator: bool) -> None:
    owner = make_user(db, "bundle_owner")
    project = _make_project(db, owner)
    _seed_plugin(
        db, kind="generator", stable_id="acme.generator.custom", version="2.0.0",
        users=[owner], produces=["acme.bundle@2.0.0"],
    )
    _seed_plugin(
        db, kind="solver", stable_id="acme.solver.custom", version="1.0.0",
        users=[owner], consumes=["acme.bundle@1.0.0"],
    )
    original = configuration_domain.create_calculation_config(
        db, project_id=project.id, created_by=owner.id,
        content=_stepped_calc_content(
            generator="acme.generator.custom@1.0.0",
            solver="acme.solver.custom@1.0.0",
            evaluators=[{"evaluator": "acme.evaluator.absent@1.0.0", "parameters": {}}]
            if missing_evaluator else [],
        ),
    )
    db.commit()
    report = ecosystem_app.assess_project_plugin_compatibility(db, project_id=project.id, user_id=owner.id)
    generator = next(i for i in report["items"] if i["slot"] == "generator")
    assert generator["status"] == "incompatible"
    assert generator["reason_code"] == "stage_contract_incompatible"
    result = ecosystem_app.upgrade_project_plugin_instances(
        db, project_id=project.id, actor_user_id=owner.id, user_id_for_enablement=owner.id,
        target_keys=[generator["instance_key"]],
    )
    assert result["upgraded"] == []
    assert [f["reason_code"] for f in result["failed"]] == ["stage_contract_incompatible"]
    assert result["calculation_config_revision"] is None
    assert result["report"]["compatible"] is False
    assert configuration_domain.get_latest_calculation_config(db, project.id) == original


@pytest.mark.parametrize("solver_installed", [False, True])
def test_layer2_rejects_lost_output_regardless_of_solver(db: Session, solver_installed: bool) -> None:
    """Only the generator and evaluators contribute the requested project outputs."""
    owner = make_user(db, "outputs_owner")
    project = _make_project(db, owner)
    _seed_plugin(
        db, kind="generator", stable_id="acme.generator.custom", version="2.0.0",
        users=[owner], outputs=["solution"],
    )
    if solver_installed:
        _seed_plugin(
            db, kind="solver", stable_id="acme.solver.custom", version="1.0.0", users=[owner],
        )
    content = _stepped_calc_content(
        generator="acme.generator.custom@1.0.0", solver="acme.solver.custom@1.0.0",
    )
    assert content["outputs"] == ["solution", "metrics"] and not content["evaluators"]
    original = configuration_domain.create_calculation_config(
        db, project_id=project.id, created_by=owner.id, content=content,
    )
    db.commit()
    report = ecosystem_app.assess_project_plugin_compatibility(db, project_id=project.id, user_id=owner.id)
    generator = next(i for i in report["items"] if i["slot"] == "generator")
    assert generator["status"] == "incompatible"
    assert generator["reason_code"] == "stage_contract_incompatible"
    assert "metrics" in generator["message"]
    result = ecosystem_app.upgrade_project_plugin_instances(
        db, project_id=project.id, actor_user_id=owner.id, user_id_for_enablement=owner.id,
        target_keys=[generator["instance_key"]],
    )
    assert result["upgraded"] == []
    assert [f["reason_code"] for f in result["failed"]] == ["stage_contract_incompatible"]
    assert result["calculation_config_revision"] is None
    assert configuration_domain.get_latest_calculation_config(db, project.id) == original


@pytest.mark.parametrize("scenario", ["missing_evaluator", "current", "script"])
def test_layer2_respects_generator_solver_companion(db: Session, scenario: str) -> None:
    """An unrelated missing evaluator or pending parameter migration cannot change a solver pin."""
    owner = make_user(db, "companion_owner")
    project = _make_project(db, owner)
    gen = _seed_plugin(
        db, kind="generator", stable_id="acme.generator.custom", version="1.0.0", users=[owner],
    )
    ecosystem_domain.update_artifact(
        db, gen.id,
        metadata_json={
            **gen.metadata_json,
            "composition": {"companions": {"solver": "acme.solver.custom@1.0.0"}},
        },
    )
    _seed_plugin(
        db, kind="solver", stable_id="acme.solver.custom", version="2.0.0", users=[owner],
        migration={"entrypoint": ["python3", "migrate.py"], "from_versions": "<2.0.0"}
        if scenario == "script" else None,
    )
    original = configuration_domain.create_calculation_config(
        db, project_id=project.id, created_by=owner.id,
        content=_stepped_calc_content(
            generator="acme.generator.custom@1.0.0",
            solver="acme.solver.custom@2.0.0" if scenario == "current" else "acme.solver.custom@1.0.0",
            evaluators=[{"evaluator": "acme.evaluator.absent@1.0.0", "parameters": {}}]
            if scenario == "missing_evaluator" else [],
        ),
    )
    db.commit()
    report = ecosystem_app.assess_project_plugin_compatibility(db, project_id=project.id, user_id=owner.id)
    if scenario == "missing_evaluator":
        result = ecosystem_app.upgrade_project_plugin_instances(
            db, project_id=project.id, actor_user_id=owner.id, user_id_for_enablement=owner.id,
            target_keys=["calc_config:solver"],
        )
        assert result["calculation_config_revision"] is None
        assert result["upgraded"] == []
        assert [f["reason_code"] for f in result["failed"]] == ["stage_contract_incompatible"]
        assert configuration_domain.get_latest_calculation_config(db, project.id) == original
    assert report["compatible"] is False
    assert report["upgradeable_count"] == 0
    assert any(i["reason_code"] == "stage_contract_incompatible" for i in report["items"])


def test_layer2_three_state_assessment_covers_all_statuses_and_reasons(db: Session) -> None:
    owner = make_user(db, "assess_owner")
    proj = _make_project(db, owner)

    # Seed plugins covering all states:
    # - generator: exact match -> compatible
    _seed_plugin(db, kind="generator", stable_id="ies.generator.highs_milp", version="1.4.0", users=[owner])
    # - solver: newer version, schema compatible -> upgradeable (auto_compatible)
    _seed_plugin(db, kind="solver", stable_id="ies.solver.highs", version="1.16.1", users=[owner])
    # - eval_script: newer version + matching migration -> upgradeable (plugin_script)
    _seed_plugin(
        db,
        kind="evaluator",
        stable_id="acme.evaluator.scripted",
        version="2.0.0",
        users=[owner],
        parameters_schema={
            "type": "object",
            "additionalProperties": False,
            "required": ["new_key"],
            "properties": {"new_key": {"type": "number"}},
        },
        migration={"entrypoint": ["python3", "migrate.py"], "from_versions": ">=1.0.0,<2.0.0"},
    )
    # - eval_not_ready: pending/building -> incompatible (plugin_not_ready)
    _seed_plugin(
        db,
        kind="evaluator",
        stable_id="acme.evaluator.building",
        version="1.0.0",
        users=[owner],
        install_status="building",
    )
    # - eval_disabled: installed & ready, not enabled for owner -> incompatible (plugin_not_enabled)
    _seed_plugin(
        db,
        kind="evaluator",
        stable_id="acme.evaluator.not_enabled",
        version="1.0.0",
        users=[owner],
        enabled=False,
    )
    # - eval_platform_bad: incompatible pies -> incompatible (platform_incompatible)
    _seed_plugin(
        db,
        kind="evaluator",
        stable_id="acme.evaluator.bad_pies",
        version="1.0.0",
        users=[owner],
        pies="<1.0.0",
    )
    # - eval_older: installed 1.0.0 < instance 2.0.0 -> incompatible (installed_version_older)
    _seed_plugin(
        db,
        kind="evaluator",
        stable_id="acme.evaluator.older",
        version="1.0.0",
        users=[owner],
    )
    # - eval_no_mig: installed 2.0.0 requires new_param, no migration -> incompatible (migration_unavailable)
    _seed_plugin(
        db,
        kind="evaluator",
        stable_id="acme.evaluator.breaking",
        version="2.0.0",
        users=[owner],
        parameters_schema={
            "type": "object",
            "additionalProperties": False,
            "required": ["mandatory_v2"],
            "properties": {"mandatory_v2": {"type": "string"}},
        },
    )

    configuration_domain.create_calculation_config(
        db,
        project_id=proj.id,
        content=_stepped_calc_content(
            generator="ies.generator.highs_milp@1.4.0",
            solver="ies.solver.highs@1.15.0",
            evaluators=[
                {"evaluator": "acme.evaluator.scripted@1.0.0", "parameters": {"old_key": 1}},
                {"evaluator": "acme.evaluator.missing@1.0.0", "parameters": {}},
                {"evaluator": "acme.evaluator.building@1.0.0", "parameters": {}},
                {"evaluator": "acme.evaluator.not_enabled@1.0.0", "parameters": {}},
                {"evaluator": "acme.evaluator.bad_pies@1.0.0", "parameters": {}},
                {"evaluator": "acme.evaluator.older@2.0.0", "parameters": {}},
                {"evaluator": "acme.evaluator.breaking@1.0.0", "parameters": {}},
            ],
        ),
        created_by=owner.id,
    )
    db.commit()

    report = ecosystem_app.assess_project_plugin_compatibility(
        db, project_id=proj.id, user_id=owner.id
    )
    assert report["compatible"] is False
    assert report["upgradeable_count"] == 2
    assert report["incompatible_count"] == 6
    by_id = {item["stable_id"]: item for item in report["items"]}

    assert by_id["ies.generator.highs_milp"]["status"] == "compatible"
    assert by_id["ies.solver.highs"]["status"] == "upgradeable"
    assert by_id["ies.solver.highs"]["upgrade_mode"] == "auto_compatible"
    assert by_id["acme.evaluator.scripted"]["status"] == "upgradeable"
    assert by_id["acme.evaluator.scripted"]["upgrade_mode"] == "plugin_script"

    assert by_id["acme.evaluator.missing"]["reason_code"] == "plugin_not_installed"
    assert by_id["acme.evaluator.building"]["reason_code"] == "plugin_not_ready"
    assert by_id["acme.evaluator.not_enabled"]["reason_code"] == "plugin_not_enabled"
    assert by_id["acme.evaluator.bad_pies"]["reason_code"] == "platform_incompatible"
    assert by_id["acme.evaluator.older"]["reason_code"] == "installed_version_older"
    assert by_id["acme.evaluator.breaking"]["reason_code"] == "migration_unavailable"


def test_layer2_upgrade_appends_calc_revision_and_updates_active_generator_recipe(
    db: Session,
) -> None:
    owner = make_user(db, "upg_owner")
    proj = _make_project(db, owner)

    _seed_plugin(db, kind="generator", stable_id="ies.generator.highs_milp", version="1.4.0", users=[owner])
    _seed_plugin(db, kind="solver", stable_id="ies.solver.highs", version="1.16.1", users=[owner])
    _seed_plugin(
        db,
        kind="data_generator",
        stable_id="ies.data_generator.sample_load",
        version="1.1.0",
        users=[owner],
        output_contract={
            "schema": "ies.device-data",
            "source_mode": "data_full",
            "kind": "fixed_columns",
            "columns": [{"name": "p_load", "unit": "kW"}],
        },
        parameters_schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {"peak_kw": {"type": "number"}},
        },
    )

    v1 = configuration_domain.create_calculation_config(
        db,
        project_id=proj.id,
        content=_stepped_calc_content(
            generator="ies.generator.highs_milp@1.3.1",
            solver="ies.solver.highs@1.16.1",
        ),
        created_by=owner.id,
    )
    active_ds = dataset_domain.create_dataset(
        db,
        name="active_load",
        project_id=proj.id,
        created_by=owner.id,
        generator_recipe={
            "plugin_ref": "ies.data_generator.sample_load@1.0.0",
            "parameters": {"peak_kw": 120.0},
            "seed": 7,
            "reference_paths": [],
            "declared_output": {
                "schema": "ies.device-data",
                "resolution": "1h",
                "source_mode": "data_full",
                "columns": [{"name": "p_load", "unit": "kW"}],
            },
        },
    )
    deprecated_ds = dataset_domain.create_dataset(
        db,
        name="old_load",
        project_id=proj.id,
        created_by=owner.id,
        generator_recipe={
            "plugin_ref": "ies.data_generator.sample_load@1.0.0",
            "parameters": {"peak_kw": 50.0},
            "seed": None,
            "reference_paths": [],
        },
    )
    dataset_domain.set_dataset_status(db, deprecated_ds.id, "deprecated")
    db.commit()

    res = ecosystem_app.upgrade_project_plugin_instances(
        db,
        project_id=proj.id,
        actor_user_id=owner.id,
        user_id_for_enablement=owner.id,
        commit=True,
    )
    assert res["failed"] == []
    assert res["calculation_config_revision"] == v1.version + 1
    assert {u["instance_key"] for u in res["upgraded"]} == {
        "calc_config:generator",
        f"data_generator:{active_ds.id}",
    }
    assert res["report"]["compatible"] is True

    # Old CalcConfig revision remains untouched; latest revision has upgraded plugin ref
    v1_reloaded = configuration_domain.get_calculation_config_revision(db, proj.id, v1.version)
    latest_cfg = configuration_domain.get_latest_calculation_config(db, proj.id)
    assert v1_reloaded is not None
    assert v1_reloaded.content["generator"] == "ies.generator.highs_milp@1.3.1"
    assert latest_cfg is not None and latest_cfg.version == v1.version + 1
    assert latest_cfg.content["generator"] == "ies.generator.highs_milp@1.4.0"

    # Active dataset recipe updated; deprecated dataset untouched
    active_after = dataset_domain.get_dataset(db, active_ds.id)
    dep_after = dataset_domain.get_dataset(db, deprecated_ds.id)
    assert active_after is not None
    assert active_after.generator_recipe["plugin_ref"] == "ies.data_generator.sample_load@1.1.0"
    assert dep_after is not None
    assert dep_after.generator_recipe["plugin_ref"] == "ies.data_generator.sample_load@1.0.0"

    # Audit event recorded
    audit = db.execute(
        select(AuditLog)
        .where(AuditLog.action == "ecosystem.plugin_instances_upgraded")
        .order_by(AuditLog.id.desc())
    ).scalars().first()
    assert audit is not None and audit.entity_type == "project" and int(audit.entity_id) == proj.id


def test_layer2_plugin_script_migration_success_failure_and_invalid_output(
    db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Container-isolated migration script must handle real job_runner status='exited',
    persist valid transformed params, and leave DB uncorrupted on script failure or invalid output.
    """
    monkeypatch.setattr(upgrade_mod, "_MIGRATION_TIMEOUT_SECONDS", 0.3)
    monkeypatch.setattr(upgrade_mod, "_MIGRATION_POLL_INTERVAL", 0.02)

    owner = make_user(db, "script_owner")
    proj = _make_project(db, owner)
    _seed_plugin(db, kind="generator", stable_id="ies.generator.highs_milp", version="1.4.0", users=[owner])
    _seed_plugin(db, kind="solver", stable_id="ies.solver.highs", version="1.16.1", users=[owner])
    _seed_plugin(
        db,
        kind="evaluator",
        stable_id="acme.evaluator.migrated",
        version="2.0.0",
        users=[owner],
        parameters_schema={
            "type": "object",
            "additionalProperties": False,
            "required": ["carbon_rate"],
            "properties": {"carbon_rate": {"type": "number", "minimum": 0}},
        },
        migration={"entrypoint": ["python3", "migrate.py"], "from_versions": ">=1.0.0,<2.0.0"},
    )
    v1 = configuration_domain.create_calculation_config(
        db,
        project_id=proj.id,
        content=_stepped_calc_content(
            generator="ies.generator.highs_milp@1.4.0",
            solver="ies.solver.highs@1.16.1",
            evaluators=[
                {"evaluator": "acme.evaluator.migrated@1.0.0", "parameters": {"old_rate": 0.5}}
            ],
        ),
        created_by=owner.id,
    )
    db.commit()

    stage_root = tmp_path / "mig_stages"

    # Case A: script exits non-zero -> fails cleanly, DB untouched
    def _fail_handler(in_dir: Path, out_dir: Path, spec: StartStageSpec) -> int:
        return 1

    fail_runner = _FakeMigrationRunner(stage_root, _fail_handler)
    fail_res = ecosystem_app.upgrade_project_plugin_instances(
        db,
        project_id=proj.id,
        actor_user_id=owner.id,
        user_id_for_enablement=owner.id,
        job_runner_client=fail_runner,
        stage_root=stage_root,
        commit=True,
    )
    assert fail_res["upgraded"] == []
    assert len(fail_res["failed"]) == 1
    assert fail_res["failed"][0]["reason_code"] == "migration_script_failed"
    assert configuration_domain.get_latest_calculation_config(db, proj.id).version == v1.version

    # Case B: script exits 0 but produces params violating v2 schema -> fails cleanly, DB untouched
    def _invalid_out_handler(in_dir: Path, out_dir: Path, spec: StartStageSpec) -> int:
        (out_dir / "migration_result.json").write_text(
            json.dumps({"parameters": {"carbon_rate": -5.0}}), encoding="utf-8"
        )
        return 0

    invalid_runner = _FakeMigrationRunner(stage_root, _invalid_out_handler)
    invalid_res = ecosystem_app.upgrade_project_plugin_instances(
        db,
        project_id=proj.id,
        actor_user_id=owner.id,
        user_id_for_enablement=owner.id,
        job_runner_client=invalid_runner,
        stage_root=stage_root,
        commit=True,
    )
    assert invalid_res["upgraded"] == []
    assert len(invalid_res["failed"]) == 1
    assert invalid_res["failed"][0]["reason_code"] == "migration_output_invalid"
    assert configuration_domain.get_latest_calculation_config(db, proj.id).version == v1.version

    # Case C: script exits 0 and transforms old_rate -> carbon_rate -> upgrades cleanly
    def _ok_handler(in_dir: Path, out_dir: Path, spec: StartStageSpec) -> int:
        req = json.loads((in_dir / "migration_request.json").read_text(encoding="utf-8"))
        assert req["from_version"] == "1.0.0"
        assert req["to_version"] == "2.0.0"
        assert req["parameters"] == {"old_rate": 0.5}
        (out_dir / "migration_result.json").write_text(
            json.dumps({"parameters": {"carbon_rate": req["parameters"]["old_rate"] * 2}}),
            encoding="utf-8",
        )
        return 0

    ok_runner = _FakeMigrationRunner(stage_root, _ok_handler)
    ok_res = ecosystem_app.upgrade_project_plugin_instances(
        db,
        project_id=proj.id,
        actor_user_id=owner.id,
        user_id_for_enablement=owner.id,
        job_runner_client=ok_runner,
        stage_root=stage_root,
        commit=True,
    )
    assert ok_res["failed"] == []
    assert ok_res["report"]["compatible"] is True
    assert len(ok_res["upgraded"]) == 1
    assert ok_res["upgraded"][0]["upgrade_mode"] == "plugin_script"
    assert len(ok_runner.cleaned_ids) == 1

    latest = configuration_domain.get_latest_calculation_config(db, proj.id)
    assert latest is not None and latest.version == v1.version + 1
    assert latest.content["evaluators"] == [
        {"evaluator": "acme.evaluator.migrated@2.0.0", "parameters": {"carbon_rate": 1.0}}
    ]


def test_layer2_data_generator_upgrade_recomputes_declared_output_and_reference_paths(
    db: Session,
) -> None:
    """Upgrading a data_generator must refresh declared_output & reference_paths per new contract."""
    owner = make_user(db, "dg_owner")
    proj = _make_project(db, owner)

    # New v2.0.0 data_generator changes fixed_columns unit / column list
    _seed_plugin(
        db,
        kind="data_generator",
        stable_id="ies.data_generator.sample_load",
        version="2.0.0",
        users=[owner],
        output_contract={
            "schema": "ies.device-data",
            "source_mode": "data_full",
            "kind": "fixed_columns",
            "columns": [
                {"name": "p_load", "unit": "kW"},
                {"name": "q_load", "unit": "kvar"},
            ],
        },
        parameters_schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {"peak_kw": {"type": "number"}},
        },
    )
    ds = dataset_domain.create_dataset(
        db,
        name="load_with_v1_contract",
        project_id=proj.id,
        created_by=owner.id,
        generator_recipe={
            "plugin_ref": "ies.data_generator.sample_load@1.0.0",
            "parameters": {"peak_kw": 80.0},
            "seed": 1,
            "reference_paths": [],
            "declared_output": {
                "schema": "ies.device-data",
                "resolution": "1h",
                "source_mode": "data_full",
                "columns": [{"name": "p_load", "unit": "kW"}],
            },
        },
    )
    db.commit()

    res = ecosystem_app.upgrade_project_plugin_instances(
        db,
        project_id=proj.id,
        actor_user_id=owner.id,
        user_id_for_enablement=owner.id,
        commit=True,
    )
    assert res["failed"] == []
    updated_ds = dataset_domain.get_dataset(db, ds.id)
    assert updated_ds is not None
    assert updated_ds.generator_recipe["plugin_ref"] == "ies.data_generator.sample_load@2.0.0"
    assert updated_ds.generator_recipe["declared_output"]["columns"] == [
        {"name": "p_load", "unit": "kW"},
        {"name": "q_load", "unit": "kvar"},
    ]


# ---------------------------------------------------------------------------
# Entry 1: Official suite upgrade migrates active + archived projects
# ---------------------------------------------------------------------------


def test_entry1_upgrade_all_projects_migrates_active_and_archived_only_official(
    db: Session,
) -> None:
    admin = make_user(db, "e1_admin", role="admin")
    owner = make_user(db, "e1_owner")

    _seed_plugin(
        db,
        kind="generator",
        stable_id="ies.generator.highs_milp",
        version="1.4.0",
        users=[admin, owner],
    )
    _seed_plugin(
        db,
        kind="solver",
        stable_id="ies.solver.highs",
        version="1.16.1",
        users=[admin, owner],
    )
    _seed_plugin(
        db,
        kind="evaluator",
        stable_id="acme.evaluator.third_party",
        version="2.0.0",
        users=[admin, owner],
    )

    active_proj = _make_project(db, owner, name="活跃项目")
    archived_proj = _make_project(db, owner, name="归档项目")
    deleted_proj = _make_project(db, owner, name="已删项目")

    for proj in (active_proj, archived_proj, deleted_proj):
        configuration_domain.create_calculation_config(
            db,
            project_id=proj.id,
            content=_stepped_calc_content(
                generator="ies.generator.highs_milp@1.3.1",
                solver="ies.solver.highs@1.16.1",
                evaluators=[{"evaluator": "acme.evaluator.third_party@1.0.0", "parameters": {}}],
            ),
            created_by=owner.id,
        )
    project_domain.set_project_status(db, archived_proj.id, "archived")
    project_domain.set_project_status(db, deleted_proj.id, "deleted")
    db.commit()

    summary = ecosystem_app.upgrade_all_projects_for_official_plugins(
        db,
        actor_user_id=admin.id,
        plugin_stable_ids={"ies.generator.highs_milp"},
    )
    assert summary["projects_scanned"] == 2
    assert summary["projects_upgraded"] == 2
    assert summary["instances_upgraded"] == 2
    assert summary["failed"] == []

    for proj in (active_proj, archived_proj):
        cfg = configuration_domain.get_latest_calculation_config(db, proj.id)
        assert cfg is not None
        assert cfg.content["generator"] == "ies.generator.highs_milp@1.4.0"
        # Non-official plugin must NOT be touched by official-only upgrade
        assert cfg.content["evaluators"][0]["evaluator"] == "acme.evaluator.third_party@1.0.0"

    deleted_cfg = configuration_domain.get_latest_calculation_config(db, deleted_proj.id)
    assert deleted_cfg is not None
    assert deleted_cfg.content["generator"] == "ies.generator.highs_milp@1.3.1"


def test_entry1_bootstrap_official_suite_upgrades_plugins_then_all_projects(
    engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from test_bootstrap_official_suite import _create_fake_suite_dir, _make_fake_job_runner

    sf = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    suite, images = _create_fake_suite_dir(tmp_path / "suite", solver_version="1.15.0")
    monkeypatch.setattr(app_settings, "official_suite_dir", suite)
    stage_root = tmp_path / "stages"
    calls: list[str] = []
    opts = dict(
        official_suite_dir=suite,
        job_runner_client=_make_fake_job_runner(stage_root, images, calls),
        stage_root=stage_root,
        plugin_source_root=tmp_path / "plugin_builds",
    )

    with sf() as db:
        identity_app.seed_builtin_admin(db)
    assert bootstrap_official_suite(sf, **opts)["status"] == "initialized"

    # Create active + archived projects referencing the old official solver 1.15.0
    with sf() as db:
        owner = make_user(db, "boot_owner")
        p_active = _make_project(db, owner, name="冷启动活跃项目")
        p_archived = _make_project(db, owner, name="冷启动归档项目")
        for proj in (p_active, p_archived):
            configuration_domain.create_calculation_config(
                db,
                project_id=proj.id,
                content=_stepped_calc_content(
                    generator="ies.generator.highs_milp@1.1.0",
                    solver="ies.solver.highs@1.15.0",
                ),
                created_by=owner.id,
            )
        project_domain.set_project_status(db, p_archived.id, "archived")
        db.commit()

    # Ship upgraded official solver 1.16.1 and run convergence
    _, updated_images = _create_fake_suite_dir(suite, solver_version="1.16.1")
    images.update(updated_images)
    res = bootstrap_official_suite(sf, **opts)
    assert res["status"] == "converged"
    assert "ies.solver.highs@1.16.1" in res["installed"]
    assert res["instance_migration"]["projects_upgraded"] == 2
    assert res["instance_migration"]["instances_upgraded"] == 2

    with sf() as db:
        for pid in (p_active.id, p_archived.id):
            latest = configuration_domain.get_latest_calculation_config(db, pid)
            assert latest is not None
            assert latest.content["solver"] == "ies.solver.highs@1.16.1"


# ---------------------------------------------------------------------------
# Entry 2: Project plugin compatibility HTTP API + authorization
# ---------------------------------------------------------------------------


def test_entry2_api_assess_upgrade_and_authorization(
    client: TestClient, db: Session
) -> None:
    owner = make_user(db, "e2_owner")
    stranger = make_user(db, "e2_stranger")
    admin = make_user(db, "e2_admin", role="admin")

    _seed_plugin(db, kind="generator", stable_id="ies.generator.highs_milp", version="1.4.0", users=[owner])
    _seed_plugin(db, kind="solver", stable_id="ies.solver.highs", version="1.16.1", users=[owner])

    proj = _make_project(db, owner, name="API兼容项目")
    configuration_domain.create_calculation_config(
        db,
        project_id=proj.id,
        content=_stepped_calc_content(
            generator="ies.generator.highs_milp@1.3.1",
            solver="ies.solver.highs@1.15.0",
        ),
        created_by=owner.id,
    )
    db.commit()

    owner_h = login_headers(client, owner)
    stranger_h = login_headers(client, stranger)
    admin_h = login_headers(client, admin)

    # Stranger blocked on both GET and POST
    assert client.get(f"/api/projects/{proj.id}/plugin-compatibility", headers=stranger_h).status_code == 403
    assert (
        client.post(f"/api/projects/{proj.id}/plugin-compatibility/upgrade", headers=stranger_h).status_code
        == 403
    )

    # Admin (non-owner) has view (GET 200) but not edit (POST 403)
    assert client.get(f"/api/projects/{proj.id}/plugin-compatibility", headers=admin_h).status_code == 200
    assert (
        client.post(f"/api/projects/{proj.id}/plugin-compatibility/upgrade", headers=admin_h).status_code
        == 403
    )

    # Owner GET returns 2 upgradeable items
    resp_get = client.get(f"/api/projects/{proj.id}/plugin-compatibility", headers=owner_h)
    assert resp_get.status_code == 200, resp_get.text
    report = resp_get.json()
    assert report["compatible"] is False
    assert report["upgradeable_count"] == 2

    # Selective upgrade of generator only
    resp_partial = client.post(
        f"/api/projects/{proj.id}/plugin-compatibility/upgrade",
        json={"target_keys": ["calc_config:generator"]},
        headers=owner_h,
    )
    assert resp_partial.status_code == 200, resp_partial.text
    body_partial = resp_partial.json()
    assert [u["instance_key"] for u in body_partial["upgraded"]] == ["calc_config:generator"]
    assert body_partial["report"]["upgradeable_count"] == 1

    # Upgrade remaining
    resp_rest = client.post(
        f"/api/projects/{proj.id}/plugin-compatibility/upgrade",
        json={},
        headers=owner_h,
    )
    assert resp_rest.status_code == 200, resp_rest.text
    assert resp_rest.json()["report"]["compatible"] is True


def test_entry2_api_rejects_upgrade_on_archived_project(
    client: TestClient, db: Session
) -> None:
    owner = make_user(db, "e2_arch_owner")
    _seed_plugin(db, kind="generator", stable_id="ies.generator.highs_milp", version="1.4.0", users=[owner])
    _seed_plugin(db, kind="solver", stable_id="ies.solver.highs", version="1.16.1", users=[owner])

    proj = _make_project(db, owner, name="归档只读项目")
    configuration_domain.create_calculation_config(
        db,
        project_id=proj.id,
        content=_stepped_calc_content(
            generator="ies.generator.highs_milp@1.3.1",
            solver="ies.solver.highs@1.16.1",
        ),
        created_by=owner.id,
    )
    project_domain.set_project_status(db, proj.id, "archived")
    db.commit()

    owner_h = login_headers(client, owner)
    assert client.get(f"/api/projects/{proj.id}/plugin-compatibility", headers=owner_h).status_code == 200
    resp_upg = client.post(
        f"/api/projects/{proj.id}/plugin-compatibility/upgrade",
        json={},
        headers=owner_h,
    )
    assert resp_upg.status_code == 409, resp_upg.text


# ---------------------------------------------------------------------------
# Entry 3: Project package import confirm auto-upgrades official & returns pending
# ---------------------------------------------------------------------------


def test_entry3_confirm_import_auto_upgrades_official_and_returns_nonofficial_pending(
    client: TestClient, db: Session
) -> None:
    exporter = make_user(db, "e3_exporter")
    importer = make_user(db, "e3_importer")

    # Importer has newer official generator (1.4.0) + newer third-party evaluator (2.0.0)
    _seed_plugin(
        db,
        kind="generator",
        stable_id="ies.generator.highs_milp",
        version="1.4.0",
        users=[importer],
    )
    _seed_plugin(
        db,
        kind="solver",
        stable_id="ies.solver.highs",
        version="1.16.1",
        users=[importer],
    )
    _seed_plugin(
        db,
        kind="evaluator",
        stable_id="acme.evaluator.custom",
        version="2.0.0",
        users=[importer],
    )

    # Exported project references older official generator (1.3.1) + older third-party evaluator (1.0.0)
    src_proj = _make_project(db, exporter, name="待导入源项目")
    configuration_domain.create_calculation_config(
        db,
        project_id=src_proj.id,
        content=_stepped_calc_content(
            generator="ies.generator.highs_milp@1.3.1",
            solver="ies.solver.highs@1.16.1",
            evaluators=[{"evaluator": "acme.evaluator.custom@1.0.0", "parameters": {}}],
        ),
        created_by=exporter.id,
    )
    db.commit()

    exp_h = login_headers(client, exporter)
    exp_resp = client.post(f"/api/projects/{src_proj.id}/exports/package", headers=exp_h)
    assert exp_resp.status_code == 200, exp_resp.text
    zip_bytes = client.get(
        f"/api/projects/{src_proj.id}/exports/package/{exp_resp.json()['object_id']}/download",
        headers=exp_h,
    ).content

    imp_h = login_headers(client, importer)
    prop_resp = client.post(
        "/api/projects/import",
        files={"file": ("project.zip", zip_bytes, "application/zip")},
        headers=imp_h,
    )
    assert prop_resp.status_code == 201, prop_resp.text
    proposal_id = prop_resp.json()["proposal"]["id"]

    conf_resp = client.post(f"/api/projects/import/{proposal_id}/confirm", headers=imp_h)
    assert conf_resp.status_code == 201, conf_resp.text
    body = conf_resp.json()
    new_pid = body["project"]["id"]
    pc = body["plugin_compatibility"]

    # Official generator auto-upgraded
    assert [u["stable_id"] for u in pc["auto_upgraded"]] == ["ies.generator.highs_milp"]
    assert pc["failed_official"] == []
    # Third-party evaluator left untouched and returned in pending_items
    assert [item["stable_id"] for item in pc["pending_items"]] == ["acme.evaluator.custom"]
    assert pc["pending_items"][0]["status"] == "upgradeable"
    assert pc["pending_items"][0]["is_official"] is False

    latest = configuration_domain.get_latest_calculation_config(db, new_pid)
    assert latest is not None
    assert latest.content["generator"] == "ies.generator.highs_milp@1.4.0"
    assert latest.content["evaluators"][0]["evaluator"] == "acme.evaluator.custom@1.0.0"


# ---------------------------------------------------------------------------
# PR10: Official 2.0.0 data_generator migrate.py scripts & DAG topological upgrade
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("slug", "v1_params", "expected_v2_params"),
    [
        (
            "naive",
            {
                "source": {"dataset_id": 1, "column": "electricity_demand"},
                "method": "repeat_cycle",
                "output_mode": "data_repeat",
                "repeat_span": "day",
                "scale": 1.2,
                "annual_growth_rate": 0.03,
            },
            {
                "source": {"dataset_id": 1, "column": "electricity_demand"},
                "scale": 1.2,
                "enable_periodic_growth": True,
                "growth_period": "year",
                "period_multiplier": 1.03,
            },
        ),
        (
            "resample",
            {
                "source": {"dataset_id": 2, "column": "electricity_demand"},
                "upsample_method": "linear",
                "downsample_method": "mean",
                "output_mode": "data_repeat",
                "repeat_span": "week",
            },
            {
                "source": {"dataset_id": 2, "column": "electricity_demand"},
                "upsample_method": "linear",
                "downsample_method": "mean",
            },
        ),
        (
            "sample_load",
            {
                "output_mode": "data_repeat",
                "repeat_span": "year",
                "peak_kw": 850.0,
                "base_ratio": 0.4,
                "seasonal_amp": 0.12,
                "weekday_factor": 1.05,
                "annual_growth_rate": 0.02,
            },
            {
                "peak_kw": 850.0,
                "base_ratio": 0.4,
                "seasonal_amp": 0.12,
                "weekday_factor": 1.05,
                "annual_growth_rate": 0.02,
            },
        ),
        (
            "seasonal_joint",
            {
                "series_list": [
                    {
                        "source": {"dataset_id": 3, "column": "electricity_demand"},
                        "output_column": "demand_out",
                        "scale": 1.1,
                        "annual_growth_rate": 0.01,
                    }
                ],
                "season_length": 24,
                "seasonal_weight": 0.65,
                "smoothing_window": 48,
                "output_mode": "data_repeat",
                "repeat_span": "day",
            },
            {
                "series_list": [
                    {
                        "source": {"dataset_id": 3, "column": "electricity_demand"},
                        "output_column": "demand_out",
                        "scale": 1.1,
                        "annual_growth_rate": 0.01,
                    }
                ],
                "season_length": 24,
                "seasonal_weight": 0.65,
                "smoothing_window": 48,
            },
        ),
        (
            "tou_tariff",
            {
                "unit": "CNY/kWh",
                "output_mode": "data_repeat",
                "repeat_span": "day",
                "valley_price": 0.3,
                "flat_price": 0.65,
                "peak_price": 1.1,
                "annual_escalation": 0.02,
            },
            {
                "unit": "CNY/kWh",
                "valley_price": 0.3,
                "flat_price": 0.65,
                "peak_price": 1.1,
                "annual_escalation": 0.02,
            },
        ),
    ],
)
def test_official_v2_data_generator_migrate_scripts(
    tmp_path: Path,
    slug: str,
    v1_params: dict[str, Any],
    expected_v2_params: dict[str, Any],
) -> None:
    """All 5 official 2.0.0 data_generator migrate.py scripts strip output_mode/repeat_span."""
    import subprocess
    import sys

    import yaml

    from iesplan.computation.contracts.common import check_parameters_against_schema

    repo_root = Path(os.environ.get("PIES_REPO_ROOT", Path(__file__).resolve().parents[2]))
    plugin_dir = (
        repo_root / "market" / "artifacts" / "ies" / f"ies.data_generator.{slug}" / "2.0.0" / "plugin"
    )
    if not plugin_dir.is_dir():
        pytest.skip(f"market plugin dir not available: {plugin_dir}")

    manifest = yaml.safe_load((plugin_dir / "plugin.yaml").read_text(encoding="utf-8"))
    assert manifest["migration"] == {
        "entrypoint": ["python3", "migrate.py"],
        "from_versions": ">=1.0.0,<2.0.0",
    }

    work_in = tmp_path / "in"
    work_out = tmp_path / "out"
    work_in.mkdir()
    (work_in / "migration_request.json").write_text(
        json.dumps(
            {
                "kind": "data_generator",
                "stable_id": f"ies.data_generator.{slug}",
                "scope": "data_generator",
                "slot": None,
                "from_version": "1.0.0",
                "to_version": "2.0.0",
                "parameters": v1_params,
            }
        ),
        encoding="utf-8",
    )
    proc = subprocess.run(
        [sys.executable, str(plugin_dir / "migrate.py")],
        env={**os.environ, "PIES_WORK_IN": str(work_in), "PIES_WORK_OUT": str(work_out)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    result = json.loads((work_out / "migration_result.json").read_text(encoding="utf-8"))
    assert result == {"parameters": expected_v2_params}
    check_parameters_against_schema(
        manifest["parameters_schema"],
        result["parameters"],
        location_label=f"data_generator/ies.data_generator.{slug}@2.0.0",
    )


def test_layer2_data_generator_dag_upgrades_in_topological_order_when_downstream_id_smaller(
    db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A (sample_load@1.0.0) -> B (naive@1.0.0) with B.id < A.id upgrades A before B cleanly."""
    import subprocess
    import sys

    import yaml

    monkeypatch.setattr(upgrade_mod, "_MIGRATION_TIMEOUT_SECONDS", 5.0)
    monkeypatch.setattr(upgrade_mod, "_MIGRATION_POLL_INTERVAL", 0.01)

    repo_root = Path(os.environ.get("PIES_REPO_ROOT", Path(__file__).resolve().parents[2]))
    market_ies = repo_root / "market" / "artifacts" / "ies"
    sl_dir = market_ies / "ies.data_generator.sample_load" / "2.0.0" / "plugin"
    nv_dir = market_ies / "ies.data_generator.naive" / "2.0.0" / "plugin"
    if not (sl_dir.is_dir() and nv_dir.is_dir()):
        pytest.skip("market 2.0.0 data_generator plugins not available")

    sl_manifest = yaml.safe_load((sl_dir / "plugin.yaml").read_text(encoding="utf-8"))
    nv_manifest = yaml.safe_load((nv_dir / "plugin.yaml").read_text(encoding="utf-8"))

    owner = make_user(db, "dag_topo_owner")
    proj = _make_project(db, owner, name="DAG拓扑序升级")

    _seed_plugin(
        db,
        kind="data_generator",
        stable_id="ies.data_generator.sample_load",
        version="2.0.0",
        users=[owner],
        parameters_schema=sl_manifest["parameters_schema"],
        output_contract=sl_manifest["output_contract"],
        migration=sl_manifest["migration"],
    )
    _seed_plugin(
        db,
        kind="data_generator",
        stable_id="ies.data_generator.naive",
        version="2.0.0",
        users=[owner],
        parameters_schema=nv_manifest["parameters_schema"],
        output_contract=nv_manifest["output_contract"],
        migration=nv_manifest["migration"],
    )

    # Create B first so B.id < A.id, then wire B -> A (upstream A has legacy data_repeat declared_output)
    ds_b = dataset_domain.create_dataset(
        db,
        name="downstream_b",
        project_id=proj.id,
        created_by=owner.id,
        generator_recipe=None,
    )
    ds_a = dataset_domain.create_dataset(
        db,
        name="upstream_a",
        project_id=proj.id,
        created_by=owner.id,
        generator_recipe={
            "plugin_ref": "ies.data_generator.sample_load@1.0.0",
            "parameters": {
                "output_mode": "data_repeat",
                "repeat_span": "day",
                "peak_kw": 500.0,
            },
            "seed": 1,
            "reference_paths": [],
            "declared_output": {
                "schema": "ies.device-data",
                "resolution": "1h",
                "source_mode": "data_repeat",
                "columns": [{"name": "electricity_demand", "unit": "kW"}],
            },
        },
    )
    assert ds_b.id < ds_a.id
    dataset_domain.update_dataset_recipe(
        db,
        ds_b.id,
        {
            "plugin_ref": "ies.data_generator.naive@1.0.0",
            "parameters": {
                "source": {"dataset_id": ds_a.id, "column": "electricity_demand"},
                "method": "repeat_cycle",
                "output_mode": "data_repeat",
                "repeat_span": "day",
                "scale": 1.15,
            },
            "seed": 2,
            "reference_paths": ["source"],
            "declared_output": {
                "schema": "ies.device-data",
                "resolution": "1h",
                "source_mode": "data_repeat",
                "columns": [{"name": "electricity_demand", "unit": "kW"}],
            },
        },
    )
    db.commit()

    scripts_by_id = {
        "ies.data_generator.sample_load": sl_dir / "migrate.py",
        "ies.data_generator.naive": nv_dir / "migrate.py",
    }
    execution_order: list[str] = []

    def _run_real_migrate(in_dir: Path, out_dir: Path, spec: StartStageSpec) -> int:
        req = json.loads((in_dir / "migration_request.json").read_text(encoding="utf-8"))
        stable_id = str(req["stable_id"])
        execution_order.append(stable_id)
        proc = subprocess.run(
            [sys.executable, str(scripts_by_id[stable_id])],
            env={**os.environ, "PIES_WORK_IN": str(in_dir), "PIES_WORK_OUT": str(out_dir)},
            capture_output=True,
            text=True,
            check=False,
        )
        return proc.returncode

    stage_root = tmp_path / "dag_topo_stages"
    runner = _FakeMigrationRunner(stage_root, _run_real_migrate)
    res = ecosystem_app.upgrade_project_plugin_instances(
        db,
        project_id=proj.id,
        actor_user_id=owner.id,
        user_id_for_enablement=owner.id,
        job_runner_client=runner,
        stage_root=stage_root,
        commit=True,
    )
    assert res["failed"] == []
    assert res["report"]["compatible"] is True
    assert execution_order == ["ies.data_generator.sample_load", "ies.data_generator.naive"]
    assert [u["dataset_id"] for u in res["upgraded"]] == [ds_a.id, ds_b.id]

    a_after = dataset_domain.get_dataset(db, ds_a.id)
    b_after = dataset_domain.get_dataset(db, ds_b.id)
    assert a_after is not None and b_after is not None
    assert a_after.generator_recipe["plugin_ref"] == "ies.data_generator.sample_load@2.0.0"
    assert a_after.generator_recipe["parameters"] == {"peak_kw": 500.0}
    assert a_after.generator_recipe["declared_output"]["source_mode"] == "data_full"
    assert b_after.generator_recipe["plugin_ref"] == "ies.data_generator.naive@2.0.0"
    assert b_after.generator_recipe["parameters"] == {
        "source": {"dataset_id": ds_a.id, "column": "electricity_demand"},
        "scale": 1.15,
        "enable_periodic_growth": False,
        "growth_period": "year",
        "period_multiplier": 1.0,
    }
    assert b_after.generator_recipe["declared_output"]["source_mode"] == "data_full"


def test_official_tou_tariff_v3_migrate_script_and_schema(tmp_path: Path) -> None:
    """`ies.data_generator.tou_tariff@3.0.0` migrate.py converts <3.0.0 tariff prices into 24h periods."""
    import subprocess
    import sys

    import yaml

    from iesplan.computation.contracts.common import check_parameters_against_schema
    from iesplan.dataset.dag import validate_generator_parameter_semantics

    repo_root = Path(os.environ.get("PIES_REPO_ROOT", Path(__file__).resolve().parents[2]))
    plugin_dir = (
        repo_root / "market" / "artifacts" / "ies" / "ies.data_generator.tou_tariff" / "3.0.0" / "plugin"
    )
    if not plugin_dir.is_dir():
        pytest.skip(f"market plugin dir not available: {plugin_dir}")

    manifest = yaml.safe_load((plugin_dir / "plugin.yaml").read_text(encoding="utf-8"))
    assert manifest["migration"] == {
        "entrypoint": ["python3", "migrate.py"],
        "from_versions": ">=1.0.0,<3.0.0",
    }

    for from_ver, legacy_params in (
        (
            "1.0.0",
            {
                "unit": "CNY/kWh",
                "output_mode": "data_repeat",
                "repeat_span": "day",
                "valley_price": 0.25,
                "flat_price": 0.62,
                "peak_price": 1.15,
                "annual_escalation": 0.02,
            },
        ),
        (
            "2.0.0",
            {
                "unit": "USD/kWh",
                "valley_price": -0.05,
                "flat_price": 0.12,
                "peak_price": 0.35,
            },
        ),
    ):
        work_in = tmp_path / f"in_{from_ver}"
        work_out = tmp_path / f"out_{from_ver}"
        work_in.mkdir()
        (work_in / "migration_request.json").write_text(
            json.dumps(
                {
                    "kind": "data_generator",
                    "stable_id": "ies.data_generator.tou_tariff",
                    "scope": "data_generator",
                    "slot": None,
                    "from_version": from_ver,
                    "to_version": "3.0.0",
                    "parameters": legacy_params,
                }
            ),
            encoding="utf-8",
        )
        proc = subprocess.run(
            [sys.executable, str(plugin_dir / "migrate.py")],
            env={**os.environ, "PIES_WORK_IN": str(work_in), "PIES_WORK_OUT": str(work_out)},
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        migrated = json.loads((work_out / "migration_result.json").read_text(encoding="utf-8"))["parameters"]
        assert "output_mode" not in migrated and "repeat_span" not in migrated
        assert not ({"valley_price", "flat_price", "peak_price"} & set(migrated))
        assert len(migrated["periods"]) == 6
        assert migrated["periods"][0] == {
            "label": "谷段",
            "start": "22:00",
            "end": "07:00",
            "price": legacy_params["valley_price"],
        }
        check_parameters_against_schema(
            manifest["parameters_schema"],
            migrated,
            location_label="data_generator/ies.data_generator.tou_tariff@3.0.0",
        )
        validate_generator_parameter_semantics(
            manifest["parameters_schema"],
            migrated,
            baseline_resolution="1h",
            target_descs={},
        )
