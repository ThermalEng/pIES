"""Offline official suite installation, upgrade and default member enablement."""

from __future__ import annotations

import json
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from device_testkit import OFFICIAL_DEVICE_IDS
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import iesplan.audit.persistence  # noqa: F401
import iesplan.configuration.persistence  # noqa: F401
import iesplan.dataset.persistence  # noqa: F401
import iesplan.ecosystem.persistence  # noqa: F401
import iesplan.identity.persistence  # noqa: F401
import iesplan.package.persistence  # noqa: F401
import iesplan.project.persistence  # noqa: F401
import iesplan.results.persistence  # noqa: F401
import iesplan.storage.persistence  # noqa: F401
import iesplan.tasks.persistence  # noqa: F401
from iesplan import __version__
from iesplan import ecosystem as ecosystem_domain
from iesplan.application import ecosystem as ecosystem_app
from iesplan.application import identity as identity_app
from iesplan.application.ecosystem.bootstrap_suite import (
    KEY_OFFICIAL_SUITE_INITIALIZED,
    OFFICIAL_STAGE_PLUGIN_IDS,
    OFFICIAL_SUITE_WITH_DEVICES,
    bootstrap_official_suite,
)
from iesplan.computation.runtime.job_runner_client import JobRunnerClient
from iesplan.config import settings as app_settings
from iesplan.db import Base
from iesplan.storage import service as storage_service
from iesplan.storage.adapters.filesystem import FileSystemBlobStore

OFFICIAL_SUITE_IDS = set(OFFICIAL_STAGE_PLUGIN_IDS + OFFICIAL_DEVICE_IDS)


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


def _make_minimal_plugin_zip(
    plugin_id: str,
    version: str,
    kind: str,
    *,
    consumes: list[str],
    produces: list[str],
    expected_filename: str,
    expected_payload: dict[str, Any] | str,
    output_contract_lines: list[str] | None = None,
    pies: str,
) -> bytes:
    import io

    buf = io.BytesIO()
    yaml_text = "\n".join(
        [
            "schema: ies.algorithm-plugin",
            'schema_version: "1.0.0"',
            f"plugin_id: {plugin_id}",
            f'version: "{version}"',
            f"kind: {kind}",
            "name:",
            f'  en_us: "{plugin_id}"',
            f'  zh_cn: "{plugin_id}"',
            f'description: "Official test plugin {plugin_id}"',
            'license: "MPL-2.0"',
            "runtime:",
            "  language: python",
            '  python: "3.12"',
            "  entrypoint:",
            "    - python3",
            "    - stage.py",
            "compatibility:",
            f'  pies: "{pies}"',
            "consumes:",
            *[f"  - {c}" for c in consumes],
            "produces:",
            *[f"  - {p}" for p in produces],
            *(output_contract_lines or []),
            *(
                [
                    "modes:",
                    "  - planning",
                    "precisions:",
                    "  - low",
                    "  - medium",
                    "  - high",
                    "outputs:",
                    "  - solution",
                    "  - metrics",
                ]
                if kind in ("generator", "algorithm")
                else (["outputs:", "  - solution", "  - metrics"] if kind == "evaluator" else [])
            ),
            "parameters_schema:",
            "  type: object",
            "  additionalProperties: false",
            "  properties: {}",
            "resources:",
            "  default:",
            "    cpu: 1",
            "    memory_mb: 256",
            "    timeout_seconds: 30",
            "    process_limit: 16",
            "  maximum:",
            "    cpu: 2",
            "    memory_mb: 512",
            "    timeout_seconds: 60",
            "    process_limit: 32",
            "tests:",
            "  - id: minimal",
            "    in: tests/minimal/in",
            "    expected: tests/minimal/expected",
            "",
        ]
    )
    expected_text = (
        expected_payload
        if isinstance(expected_payload, str)
        else json.dumps(expected_payload, sort_keys=True)
    )
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("plugin.yaml", yaml_text)
        zf.writestr("README.md", f"# {plugin_id}\n")
        zf.writestr("LICENSE", "MPL-2.0\n")
        zf.writestr("stage.py", "def run(ctx):\n    pass\n")
        zf.writestr("tests/minimal/in/request.json", json.dumps({"ok": True}))
        zf.writestr(f"tests/minimal/expected/{expected_filename}", expected_text)
    return buf.getvalue()


def _create_fake_suite_dir(
    suite_dir: Path,
    *,
    generator_id: str = "ies.generator.milp",
    generator_version: str = "1.0.0",
    solver_version: str = "1.7.2",
    finance_pies: str = ">=1.3.0,<3.0.0",
) -> tuple[Path, dict[str, tuple[str, dict[str, Any] | str]]]:
    suite_dir.mkdir(parents=True, exist_ok=True)
    sample_device_csv = (
        "# schema: ies.device-data\n"
        "# schema_version: 1.0.0\n"
        "# dataset_id: dataset_1\n"
        "# source_mode: data_full\n"
        "# resolution: 1h\n"
        "# unit.electricity_demand: kW\n"
        "step,electricity_demand\n"
        + "".join(f"{step},100.0\n" for step in range(24))
    )
    sample_price_csv = (
        "# schema: ies.device-data\n"
        "# schema_version: 1.0.0\n"
        "# dataset_id: dataset_1\n"
        "# source_mode: data_full\n"
        "# resolution: 1h\n"
        "# unit.price: CNY/kWh\n"
        "step,price\n"
        + "".join(f"{step},0.5\n" for step in range(24))
    )
    device_data_contract = [
        "output_contract:",
        "  schema: ies.device-data",
        "  source_mode: data_full",
        "  kind: fixed_columns",
        "  columns:",
        "    - name: electricity_demand",
        "      unit: kW",
    ]
    price_series_contract = [
        "output_contract:",
        "  schema: ies.device-data",
        "  source_mode: data_full",
        "  kind: fixed_columns",
        "  columns:",
        "    - name: price",
        "      unit: CNY/kWh",
    ]
    specs: list[tuple[str, str, str, list[str], list[str], str, dict[str, Any] | str, list[str] | None]] = [
        (
            "data_generator",
            "ies.data_generator.sample_load",
            "1.0.0",
            ["ies.data-generator-input@1.0.0"],
            ["ies.device-data@1.0.0"],
            "output.csv",
            sample_device_csv,
            device_data_contract,
        ),
        (
            "data_generator",
            "ies.data_generator.tou_tariff",
            "3.0.0",
            ["ies.data-generator-input@1.0.0"],
            ["ies.device-data@1.0.0"],
            "output.csv",
            sample_price_csv,
            price_series_contract,
        ),
        (
            "data_generator",
            "ies.data_generator.monthly_tou",
            "2.0.0",
            ["ies.data-generator-input@1.0.0"],
            ["ies.device-data@1.0.0"],
            "output.csv",
            sample_price_csv,
            price_series_contract,
        ),
        (
            "data_generator",
            "ies.data_generator.naive",
            "1.0.0",
            ["ies.data-generator-input@1.0.0"],
            ["ies.device-data@1.0.0"],
            "output.csv",
            sample_device_csv,
            device_data_contract,
        ),
        (
            "data_generator",
            "ies.data_generator.seasonal_joint",
            "1.0.0",
            ["ies.data-generator-input@1.0.0"],
            ["ies.device-data@1.0.0"],
            "output.csv",
            sample_device_csv,
            device_data_contract,
        ),
        (
            "data_generator",
            "ies.data_generator.resample",
            "1.0.0",
            ["ies.data-generator-input@1.0.0"],
            ["ies.device-data@1.0.0"],
            "output.csv",
            sample_device_csv,
            device_data_contract,
        ),
        (
            "data_generator",
            "ies.data_generator.formula",
            "1.0.0",
            ["ies.data-generator-input@1.0.0"],
            ["ies.device-data@1.0.0"],
            "output.csv",
            sample_device_csv,
            device_data_contract,
        ),
        (
            "generator",
            generator_id,
            generator_version,
            ["ies.stage-input@1.0.0"],
            ["ies.solver-bundle.mps@1.0.0"],
            "bundle/bundle.yaml",
            {
                "schema": "ies.solver-bundle",
                "schema_version": "1.0.0",
                "bundle": {
                    "generator": f"{generator_id}@{generator_version}",
                    "contract": "ies.solver-bundle.mps@1.0.0",
                },
                "inputs": [{"path": "input/problem.mps", "media_type": "application/mps"}],
                "outputs": [
                    {
                        "path": "output/primal_solution.json",
                        "media_type": "application/json",
                        "required": True,
                    }
                ],
                "extensions": {},
            },
            None,
        ),
        (
            "solver",
            "ies.solver.highs",
            solver_version,
            ["ies.solver-bundle.mps@1.0.0"],
            ["ies.primal-solution@1.0.0"],
            "primal_solution.json",
            {
                "schema": "ies.primal-solution",
                "schema_version": "1.0.0",
                "math_status": "solved",
                "termination_reason": "optimal",
                "has_feasible_solution": True,
                "column_count": 1,
                "values": [0],
                "objective_value": 0,
                "best_bound": 0,
                "relative_gap": 0,
                "receipt": {"solver": "ies.solver.highs@1.16.1"},
            },
            None,
        ),
        (
            "evaluator",
            "ies.evaluator.finance",
            "1.2.0",
            ["ies.engineering-solution@1.0.0"],
            ["ies.financial-evaluation@1.0.0"],
            "financial_evaluation.json",
            {
                "schema": "ies.financial-evaluation",
                "schema_version": "1.0.0",
                "status": "evaluated",
                "perspective": "project",
                "evaluation_years": 1,
                "construction_period": 0,
                "operation_years": 1,
                "currency": "CNY",
                "price_basis": "constant",
                "base_year": 2026,
                "profile_id": "test",
                "discount_rate": 0,
                "construction_total": "0",
                "construction_total_unit": "CNY",
                "annual_fixed_om": "0",
                "payments_applied": [],
                "salvage_recoveries": [],
                "net_cashflows": ["0"],
                "cost_items": [],
                "amounts": [],
                "cash_movements": [],
                "assets": [],
                "construction_units": [],
                "annual_operation": [],
                "monthly_demand": [],
                "monthly_tiered_bills": [],
                "tax_cash": {
                    "vat": [],
                    "vat_categories": [],
                    "refunds": [],
                    "income": [],
                    "depreciation": [],
                    "loss_balances": [],
                    "derived": [],
                },
                "annual_net_flows": ["0"],
                "comparison": {"mode": "absolute"},
                "evaluation": {
                    "rows": [],
                    "npv": "0",
                    "npv_unit": "CNY",
                    "irr": None,
                    "irr_status": "no_root",
                    "static_payback": None,
                    "static_status": "not_recovered",
                    "dynamic_payback": None,
                    "dynamic_status": "not_recovered",
                },
            },
            None,
        ),
    ]
    manifest_entries = []
    expected_by_image: dict[str, tuple[str, dict[str, Any] | str]] = {}
    for kind, pid, ver, consumes, produces, exp_rel, exp_body, output_contract_lines in specs:
        filename = f"{pid}-{ver}.algorithm.zip"
        pies = finance_pies if kind == "evaluator" else ">=1.3.0,<3.0.0"
        zbytes = _make_minimal_plugin_zip(
            pid,
            ver,
            kind,
            consumes=consumes,
            produces=produces,
            expected_filename=exp_rel,
            expected_payload=exp_body,
            output_contract_lines=output_contract_lines,
            pies=pies,
        )
        (suite_dir / filename).write_bytes(zbytes)
        manifest_entries.append({
            "kind": kind, "id": pid, "version": ver, "file": filename, "compatibility": {"pies": pies},
        })
        expected_by_image[f"pies-plugin/{pid}:{ver}"] = (exp_rel, exp_body)

    from device_testkit import read_official_device_yaml

    for type_id in OFFICIAL_DEVICE_IDS:
        yaml_text = read_official_device_yaml(type_id)
        filename = f"{type_id}-r1.device.yaml"
        (suite_dir / filename).write_bytes(yaml_text.encode("utf-8"))
        manifest_entries.append({"kind": "device_model", "id": type_id, "revision": 1, "file": filename})

    (suite_dir / "manifest.json").write_text(
        json.dumps(
            {
                "schema": "ies.official-suite",
                "schema_version": "1.0.0",
                "artifacts": manifest_entries,
            }
        ),
        encoding="utf-8",
    )
    return suite_dir, expected_by_image


def _make_fake_job_runner(
    stage_root: Path,
    expected_by_image: dict[str, tuple[str, dict[str, Any] | str]],
    build_calls: list[str],
) -> JobRunnerClient:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v1/plugins/build":
            body = json.loads(request.content.decode("utf-8"))
            img = f"pies-plugin/{body['plugin_id']}:{body['version']}"
            build_calls.append(img)
            return httpx.Response(
                200,
                json={
                    "image": img,
                    "plugin_id": body["plugin_id"],
                    "version": body["version"],
                    "built_at": "2026-11-30T00:00:00Z",
                    "logs": ["ok"],
                },
            )
        if path == "/v1/stages/start":
            body = json.loads(request.content.decode("utf-8"))
            exec_id = body["stage_execution_id"]
            img = body["image"]
            rel, payload = expected_by_image[img]
            ws_rel = body.get("workspace_rel") or exec_id
            out_file = stage_root / ws_rel / "out" / rel
            out_file.parent.mkdir(parents=True, exist_ok=True)
            out_file.write_text(
                payload if isinstance(payload, str) else json.dumps(payload, sort_keys=True),
                encoding="utf-8",
            )
            return httpx.Response(
                200,
                json={
                    "stage_execution_id": exec_id,
                    "container_id": f"cid-{exec_id}",
                    "container_name": f"pies-stage-{exec_id}",
                    "attempt_id": body["attempt_id"],
                    "stage_id": body["stage_id"],
                    "image": img,
                    "workspace_rel": ws_rel,
                    "running": False,
                    "status": "exited",
                    "exit_code": 0,
                    "termination_reason": "normal",
                    "started_at": "2026-11-30T00:00:00Z",
                    "finished_at": "2026-11-30T00:00:01Z",
                    "resources": {},
                    "iterations": {},
                    "output_files": [rel],
                },
            )
        if path.startswith("/v1/stages/") and request.method == "GET":
            exec_id = path.rsplit("/", 1)[-1]
            return httpx.Response(
                200,
                json={
                    "stage_execution_id": exec_id,
                    "container_id": f"cid-{exec_id}",
                    "container_name": f"pies-stage-{exec_id}",
                    "attempt_id": "selftest",
                    "stage_id": "test",
                    "image": "pies-plugin/test:1.0.0",
                    "workspace_rel": exec_id,
                    "running": False,
                    "status": "exited",
                    "exit_code": 0,
                    "termination_reason": "normal",
                    "started_at": "2026-11-30T00:00:00Z",
                    "finished_at": "2026-11-30T00:00:01Z",
                    "resources": {},
                    "iterations": {},
                    "output_files": [],
                },
            )
        if path.endswith("/cleanup"):
            exec_id = path.split("/")[-2]
            return httpx.Response(
                200,
                json={
                    "stage_execution_id": exec_id,
                    "status": "cleaned",
                    "container_removed": True,
                    "workspace_removed": True,
                },
            )
        if path == "/v1/plugins/images/delete":
            body = json.loads(request.content.decode("utf-8"))
            return httpx.Response(200, json={"image": body.get("image", ""), "deleted": True})
        return httpx.Response(404, json={"detail": f"unexpected {path}"})

    return JobRunnerClient(
        "http://job_runner.test:8090",
        client=httpx.Client(
            base_url="http://job_runner.test:8090",
            transport=httpx.MockTransport(handler),
        ),
    )


def test_bootstrap_official_suite_cold_start_restart_and_new_user_enablement(
    engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sf = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    stage_root = tmp_path / "stages"
    plugin_src_root = tmp_path / "plugin_builds"
    suite_dir, expected_by_image = _create_fake_suite_dir(tmp_path / "official-suite")
    monkeypatch.setattr(app_settings, "official_suite_dir", suite_dir)

    with sf() as db:
        identity_app.seed_builtin_admin(db)

    # 1. Missing job_runner_client skips cleanly WITHOUT setting official_suite_initialized=True
    skipped = bootstrap_official_suite(
        sf,
        job_runner_client=None,
        official_suite_dir=suite_dir,
        stage_root=stage_root,
        plugin_source_root=plugin_src_root,
    )
    assert skipped["status"] == "skipped"
    with sf() as db:
        assert identity_app.get_app_setting(db, KEY_OFFICIAL_SUITE_INITIALIZED, False) is False

    # 2. First real cold start installs all 4 official plugins via standard ecosystem pipeline
    build_calls: list[str] = []
    jr = _make_fake_job_runner(stage_root, expected_by_image, build_calls)
    res = bootstrap_official_suite(
        sf,
        job_runner_client=jr,
        official_suite_dir=suite_dir,
        stage_root=stage_root,
        plugin_source_root=plugin_src_root,
    )
    assert res["status"] == "initialized"
    assert len(res["installed"]) == len(OFFICIAL_SUITE_IDS) == 21
    assert len(build_calls) == len(OFFICIAL_STAGE_PLUGIN_IDS) == 10

    with sf() as db:
        assert (
            identity_app.get_app_setting(db, KEY_OFFICIAL_SUITE_INITIALIZED)
            == OFFICIAL_SUITE_WITH_DEVICES
        )
        admin = identity_app.get_user_by_username(db, "admin")
        assert admin is not None
        enabled = ecosystem_domain.list_enabled_artifacts_for_user(db, admin.id)
        assert {a.stable_id for a in enabled} == OFFICIAL_SUITE_IDS
        assert all(a.source_origin == "offline_import" for a in enabled)

        # Admin disables one official plugin for themselves
        finance = next(a for a in enabled if a.stable_id == "ies.evaluator.finance")
        ecosystem_app.set_member_artifact_enabled_case(db, admin, finance.id, enabled=False)

    # 3. Normal restart must NEVER re-build or re-enable disabled official plugin
    res2 = bootstrap_official_suite(
        sf,
        job_runner_client=jr,
        official_suite_dir=suite_dir,
        stage_root=stage_root,
        plugin_source_root=plugin_src_root,
    )
    assert res2["status"] == "already_initialized"
    assert len(build_calls) == len(OFFICIAL_STAGE_PLUGIN_IDS)  # No extra builds!
    with sf() as db:
        admin = identity_app.get_user_by_username(db, "admin")
        assert admin is not None
        enabled_after = ecosystem_domain.list_enabled_artifacts_for_user(db, admin.id)
        assert "ies.evaluator.finance" not in {a.stable_id for a in enabled_after}

        # 4. Newly created user automatically receives all approved+ready official suite artifacts
        eng = identity_app.create_user(
            db, "alice_eng", "AlicePass123!", role="engineer", force_password_change=False
        )
        eng_enabled = ecosystem_domain.list_enabled_artifacts_for_user(db, eng.id)
        assert {a.stable_id for a in eng_enabled} == OFFICIAL_SUITE_IDS

        # 5. If admin globally uninstalls/disables an official plugin (install_status='disabled'),
        #    subsequent new users do NOT receive that disabled plugin.
        solver = ecosystem_domain.get_artifact_by_stable_id(db, "solver", "ies.solver.highs")
        battery = ecosystem_domain.get_artifact_by_stable_id(db, "device_model", "ies.device.battery")
        assert solver is not None
        assert battery is not None and battery.version == "1"
        ecosystem_domain.update_artifact(db, solver.id, install_status="disabled")
        ecosystem_domain.update_artifact(db, battery.id, install_status="disabled")
        db.commit()

        eng2 = identity_app.create_user(
            db, "bob_eng", "BobPass1234!", role="engineer", force_password_change=False
        )
        eng2_enabled = ecosystem_domain.list_enabled_artifacts_for_user(db, eng2.id)
        assert {a.stable_id for a in eng2_enabled} == OFFICIAL_SUITE_IDS - {
            "ies.solver.highs", "ies.device.battery",
        }


def test_plugin_only_installation_adds_devices_without_restoring_disabled_plugins(
    engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sf = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    suite_dir, expected_by_image = _create_fake_suite_dir(tmp_path / "official-suite")
    monkeypatch.setattr(app_settings, "official_suite_dir", suite_dir)
    manifest_path = suite_dir / "manifest.json"
    full_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    plugin_manifest = {
        **full_manifest,
        "artifacts": [
            item for item in full_manifest["artifacts"] if item["kind"] != "device_model"
        ],
    }
    manifest_path.write_text(json.dumps(plugin_manifest), encoding="utf-8")
    with sf() as db:
        identity_app.seed_builtin_admin(db)

    stage_root = tmp_path / "stages"
    build_calls: list[str] = []
    opts = {
        "job_runner_client": _make_fake_job_runner(stage_root, expected_by_image, build_calls),
        "official_suite_dir": suite_dir,
        "stage_root": stage_root,
        "plugin_source_root": tmp_path / "plugin_builds",
    }
    assert bootstrap_official_suite(sf, **opts)["status"] == "initialized"
    with sf() as db:
        assert identity_app.get_app_setting(db, KEY_OFFICIAL_SUITE_INITIALIZED) is True
        member = identity_app.create_user(
            db, "upgrade_eng", "UpgradePass123!", role="engineer", force_password_change=False
        )
        finance = ecosystem_domain.get_artifact_by_stable_id(db, "evaluator", "ies.evaluator.finance")
        ecosystem_app.set_member_artifact_enabled_case(db, member, finance.id, enabled=False)

    manifest_path.write_text(json.dumps(full_manifest), encoding="utf-8")
    upgraded = bootstrap_official_suite(sf, **opts)
    assert upgraded["status"] == "initialized"
    assert set(upgraded["installed"]) == {f"{stable_id}@r1" for stable_id in OFFICIAL_DEVICE_IDS}
    assert len(build_calls) == len(OFFICIAL_STAGE_PLUGIN_IDS)
    assert bootstrap_official_suite(sf, **opts)["status"] == "already_initialized"
    with sf() as db:
        enabled = ecosystem_domain.list_enabled_artifacts_for_user(db, member.id)
        assert {a.stable_id for a in enabled} == OFFICIAL_SUITE_IDS - {"ies.evaluator.finance"}


def test_bootstrap_official_suite_retries_build_failed_plugin_on_restart(
    engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Initial build failure must fail visibly without flagging ready, and retry cleanly on restart."""
    sf = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    suite_dir, expected_by_image = _create_fake_suite_dir(tmp_path / "official-suite")
    monkeypatch.setattr(app_settings, "official_suite_dir", suite_dir)
    with sf() as db:
        identity_app.seed_builtin_admin(db)

    stage_root = tmp_path / "stages"
    build_calls: list[str] = []
    flaky_state = {"fail_first_solver": True}
    fake_jr = _make_fake_job_runner(stage_root, expected_by_image, build_calls)
    orig_build_plugin = fake_jr.build_plugin

    def flaky_build_plugin(
        plugin_id: str, version: str, source_rel: str, **kwargs: Any
    ) -> Any:
        if plugin_id == "ies.solver.highs" and flaky_state["fail_first_solver"]:
            flaky_state["fail_first_solver"] = False
            build_calls.append(f"{plugin_id}@{version}:fail")
            raise RuntimeError("transient docker build error")
        return orig_build_plugin(plugin_id, version, source_rel, **kwargs)

    monkeypatch.setattr(fake_jr, "build_plugin", flaky_build_plugin)
    opts = {
        "job_runner_client": fake_jr,
        "official_suite_dir": suite_dir,
        "stage_root": stage_root,
        "plugin_source_root": tmp_path / "plugin_builds",
    }

    with pytest.raises(Exception, match="transient docker build error"):
        bootstrap_official_suite(sf, **opts)

    with sf() as db:
        assert identity_app.get_app_setting(db, KEY_OFFICIAL_SUITE_INITIALIZED) is None
        solver_rec = ecosystem_domain.get_artifact_by_stable_id(db, "solver", "ies.solver.highs")
        assert solver_rec is not None
        assert solver_rec.install_status == "build_failed"

    # Restart after fixing the underlying issue retries the build_failed record instead of 409.
    res = bootstrap_official_suite(sf, **opts)
    assert res["status"] == "initialized"
    with sf() as db:
        assert (
            identity_app.get_app_setting(db, KEY_OFFICIAL_SUITE_INITIALIZED)
            == "with_devices"
        )
        solver_rec = ecosystem_domain.get_artifact_by_stable_id(db, "solver", "ies.solver.highs")
        assert solver_rec is not None
        assert solver_rec.install_status == "ready"


def test_first_upgrade_adds_missing_items_then_refreshes_only_changed_official_items(
    engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sf = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    suite, images = _create_fake_suite_dir(tmp_path / "suite")
    monkeypatch.setattr(app_settings, "official_suite_dir", suite)
    calls: list[str] = []
    stage = tmp_path / "stages"
    opts = dict(
        official_suite_dir=suite,
        job_runner_client=_make_fake_job_runner(stage, images, calls),
        stage_root=stage,
        plugin_source_root=tmp_path / "plugin_builds",
    )
    manifest = suite / "manifest.json"
    full = json.loads(manifest.read_text())
    battery = "ies.device.battery"
    manifest.write_text(json.dumps({
        **full, "artifacts": [item for item in full["artifacts"] if item["id"] != battery],
    }))
    with sf() as db:
        identity_app.seed_builtin_admin(db)
    assert bootstrap_official_suite(sf, **opts)["status"] == "initialized"
    with sf() as db:
        admin = identity_app.get_user_by_username(db, "admin")
        member = identity_app.create_user(db, "upgrade_member", "UpgradePass123!", role="engineer")
        # The previous release stored only the initialization marker.
        identity_app.set_app_setting(db, ecosystem_app.KEY_OFFICIAL_SUITE_SYNC_STATE, None, admin.id)
        assert len(ecosystem_domain.list_artifacts(db)) == len(OFFICIAL_SUITE_IDS) - 1
        db.commit()

    calls.clear()
    manifest.write_text(json.dumps(full))
    with sf() as db:
        assert not ecosystem_app.official_suite_status(db, suite)["in_sync"]
    assert bootstrap_official_suite(sf, **opts) == {"status": "converged", "installed": [battery + "@r1"]}
    assert not calls
    with sf() as db:
        devices = {a.stable_id: a for a in ecosystem_domain.list_artifacts(db)}
        assert devices.keys() == OFFICIAL_SUITE_IDS
        for user in (admin, member):
            assert ecosystem_domain.get_member_install(db, user.id, devices[battery].id).enabled
        solver = devices["ies.solver.highs"]
        finance = devices["ies.evaluator.finance"]
        disabled = devices["ies.device.heat_pump"]
        local = devices["ies.device.pv"]
        ecosystem_app.set_member_artifact_enabled_case(db, admin, solver.id, enabled=False)
        ecosystem_app.set_member_artifact_enabled_case(db, member, finance.id, enabled=False)
        ecosystem_app.set_member_artifact_enabled_case(db, admin, devices[battery].id, enabled=False)
        ecosystem_domain.update_artifact(db, disabled.id, install_status="disabled")
        ecosystem_domain.update_artifact(
            db, local.id, source_origin="local_upload",
            metadata_json={**local.metadata_json, "compatibility": {"pies": "<1.0.0"}},
        )
        db.commit()

    constraint = ">=1.9.0,<3.0.0"
    _, updated_images = _create_fake_suite_dir(suite, solver_version="1.16.1", finance_pies=constraint)
    images.update(updated_images)
    updated = json.loads(manifest.read_text())
    for item in updated["artifacts"]:
        if item["id"] in {battery, disabled.stable_id, local.stable_id}:
            item["revision"] = 2
    manifest.write_text(json.dumps(updated))

    result = bootstrap_official_suite(sf, **opts)
    assert set(result["installed"]) == {
        battery + "@r2", "ies.solver.highs@1.16.1", "ies.evaluator.finance@1.2.0",
    }
    assert bootstrap_official_suite(sf, **opts) == {"status": "already_initialized", "installed": []}
    assert calls == ["pies-plugin/ies.solver.highs:1.16.1", "pies-plugin/ies.evaluator.finance:1.2.0"]
    with sf() as db:
        refreshed = ecosystem_domain.get_artifact(db, finance.id)
        assert refreshed.metadata_json["compatibility"]["pies"] == constraint
        assert ecosystem_domain.get_artifact(db, local.id).object_id == local.object_id
        assert ecosystem_domain.get_artifact(db, disabled.id).version == "1"
        for artifact, version, admin_enabled in (
            (devices[battery], "2", False), (solver, "1.16.1", False), (finance, "1.2.0", True),
        ):
            for user, enabled in ((admin, admin_enabled), (member, not admin_enabled)):
                install = ecosystem_domain.get_member_install(db, user.id, artifact.id)
                assert (install.version, install.enabled) == (version, enabled)
        status = ecosystem_app.official_suite_status(db, suite)
        assert status["in_sync"] and status["synced_pies_version"] == __version__
        assert status["disabled_official_ids"] == [disabled.stable_id]
        assert len(status["incompatible_artifacts"]) == 1
        incompat = status["incompatible_artifacts"][0]
        assert {
            "id": incompat["id"],
            "kind": incompat["kind"],
            "version": incompat["version"],
            "required_pies": incompat["required_pies"],
            "actual_pies": incompat["actual_pies"],
        } == {
            "id": local.stable_id,
            "kind": "device_model",
            "version": "1",
            "required_pies": "<1.0.0",
            "actual_pies": __version__,
        }
        assert "<1.0.0" in incompat["reason"]


def test_official_replacement_inherits_disable_non_builtin_and_member_preferences(
    engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Slice 3: highs_milp -> milp inherits disable, non-builtin override, and member prefs."""
    sf = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    # Case 1: Active builtin legacy generator -> installs milp and inherits exact member enablement.
    suite1, images1 = _create_fake_suite_dir(
        tmp_path / "suite_case1",
        generator_id="ies.generator.highs_milp",
        generator_version="1.4.2",
        solver_version="1.16.2",
    )
    monkeypatch.setattr(app_settings, "official_suite_dir", suite1)
    calls1: list[str] = []
    stage1 = tmp_path / "stages_case1"
    opts1 = dict(
        official_suite_dir=suite1,
        job_runner_client=_make_fake_job_runner(stage1, images1, calls1),
        stage_root=stage1,
        plugin_source_root=tmp_path / "plugin_builds_case1",
    )
    with sf() as db:
        identity_app.seed_builtin_admin(db)
    assert bootstrap_official_suite(sf, **opts1)["status"] == "initialized"

    with sf() as db:
        admin = identity_app.get_user_by_username(db, "admin")
        assert admin is not None
        member_off = identity_app.create_user(db, "member_off", "MemberOff123!", role="engineer")
        member_on = identity_app.create_user(db, "member_on", "MemberOn123!", role="engineer")
        legacy_gen = ecosystem_domain.get_artifact_by_stable_id(
            db, "generator", "ies.generator.highs_milp"
        )
        assert legacy_gen is not None
        # Admin keeps enabled, member_off disables it, member_on stays enabled
        ecosystem_app.set_member_artifact_enabled_case(db, member_off, legacy_gen.id, enabled=False)
        db.commit()

    _, updated_images1 = _create_fake_suite_dir(
        suite1,
        generator_id="ies.generator.milp",
        generator_version="1.0.0",
        solver_version="1.16.3",
    )
    images1.update(updated_images1)
    calls1.clear()
    res1 = bootstrap_official_suite(sf, **opts1)
    assert res1["status"] == "converged"
    assert "ies.generator.milp@1.0.0" in res1["installed"]
    assert "pies-plugin/ies.generator.milp:1.0.0" in calls1

    with sf() as db:
        new_gen = ecosystem_domain.get_artifact_by_stable_id(db, "generator", "ies.generator.milp")
        assert new_gen is not None and new_gen.version == "1.0.0"
        admin_inst = ecosystem_domain.get_member_install(db, admin.id, new_gen.id)
        off_inst = ecosystem_domain.get_member_install(db, member_off.id, new_gen.id)
        on_inst = ecosystem_domain.get_member_install(db, member_on.id, new_gen.id)
        assert admin_inst is not None and admin_inst.enabled is True
        assert off_inst is not None and off_inst.enabled is False
        assert on_inst is not None and on_inst.enabled is True

    # Case 2: Admin disabled legacy ies.generator.highs_milp -> MUST NOT install/resurrect ies.generator.milp.
    with sf() as db:
        Base.metadata.drop_all(engine)
        Base.metadata.create_all(engine)
        identity_app.seed_builtin_admin(db)
    suite2, images2 = _create_fake_suite_dir(
        tmp_path / "suite_case2",
        generator_id="ies.generator.highs_milp",
        generator_version="1.4.2",
        solver_version="1.16.2",
    )
    monkeypatch.setattr(app_settings, "official_suite_dir", suite2)
    calls2: list[str] = []
    stage2 = tmp_path / "stages_case2"
    opts2 = dict(
        official_suite_dir=suite2,
        job_runner_client=_make_fake_job_runner(stage2, images2, calls2),
        stage_root=stage2,
        plugin_source_root=tmp_path / "plugin_builds_case2",
    )
    assert bootstrap_official_suite(sf, **opts2)["status"] == "initialized"
    with sf() as db:
        legacy_gen = ecosystem_domain.get_artifact_by_stable_id(
            db, "generator", "ies.generator.highs_milp"
        )
        assert legacy_gen is not None
        ecosystem_domain.update_artifact(db, legacy_gen.id, install_status="disabled")
        db.commit()

    _, updated_images2 = _create_fake_suite_dir(
        suite2,
        generator_id="ies.generator.milp",
        generator_version="1.0.0",
        solver_version="1.16.2",
    )
    images2.update(updated_images2)
    calls2.clear()
    res2 = bootstrap_official_suite(sf, **opts2)
    assert "ies.generator.milp@1.0.0" not in res2["installed"]
    assert "pies-plugin/ies.generator.milp:1.0.0" not in calls2
    with sf() as db:
        assert ecosystem_domain.get_artifact_by_stable_id(db, "generator", "ies.generator.milp") is None
    # Subsequent restart also stays quiet and never resurrects it
    assert bootstrap_official_suite(sf, **opts2) == {"status": "already_initialized", "installed": []}

    # Case 3: Non-builtin replacement (source_origin != 'offline_import') must not be overwritten.
    with sf() as db:
        Base.metadata.drop_all(engine)
        Base.metadata.create_all(engine)
        identity_app.seed_builtin_admin(db)
    suite3, images3 = _create_fake_suite_dir(
        tmp_path / "suite_case3",
        generator_id="ies.generator.highs_milp",
        generator_version="1.4.2",
        solver_version="1.16.2",
    )
    monkeypatch.setattr(app_settings, "official_suite_dir", suite3)
    calls3: list[str] = []
    stage3 = tmp_path / "stages_case3"
    opts3 = dict(
        official_suite_dir=suite3,
        job_runner_client=_make_fake_job_runner(stage3, images3, calls3),
        stage_root=stage3,
        plugin_source_root=tmp_path / "plugin_builds_case3",
    )
    assert bootstrap_official_suite(sf, **opts3)["status"] == "initialized"
    with sf() as db:
        legacy_gen = ecosystem_domain.get_artifact_by_stable_id(
            db, "generator", "ies.generator.highs_milp"
        )
        assert legacy_gen is not None
        ecosystem_domain.update_artifact(db, legacy_gen.id, source_origin="local_upload")
        db.commit()

    _, updated_images3 = _create_fake_suite_dir(
        suite3,
        generator_id="ies.generator.milp",
        generator_version="1.0.0",
        solver_version="1.16.2",
    )
    images3.update(updated_images3)
    calls3.clear()
    res3 = bootstrap_official_suite(sf, **opts3)
    assert "ies.generator.milp@1.0.0" not in res3["installed"]
    assert "pies-plugin/ies.generator.milp:1.0.0" not in calls3
    with sf() as db:
        assert ecosystem_domain.get_artifact_by_stable_id(db, "generator", "ies.generator.milp") is None
