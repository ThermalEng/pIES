"""Unit and Docker integration tests for standalone pIES Market (`pies_market`)."""

from __future__ import annotations

import ast
import hashlib
import hmac
import json
import os
import secrets
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from jsonschema import Draft202012Validator

from pies_market import (
    MarketValidationError,
    build_market_index,
    check_market_pr,
    load_strict_yaml,
    validate_device_model_file,
    validate_device_model_mapping,
)
from pies_market._contracts import (
    MarketError,
    load_contract_schema,
    load_plugin_manifest,
    validate_publishers_registry,
)

_NS_ALPHABET = "0123456789abcdefghjkmnpqrstvwxyz"


def compute_publisher_email_digest(email: str, *, hmac_secret: str) -> str:
    return hmac.new(
        hmac_secret.encode("utf-8"),
        email.strip().lower().encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def generate_public_namespace() -> str:
    return "".join(secrets.choice(_NS_ALPHABET) for _ in range(12))


def validate_market_index(index_doc: dict[str, object]) -> dict[str, object]:
    schema = load_contract_schema("market-index-1.0.0.schema.json")
    Draft202012Validator(schema).validate(index_doc)
    return index_doc


def verify_external_sha256(path: Path, expected: str, *, required: bool = True) -> str:
    del required
    actual = hashlib.sha256(path.read_bytes()).hexdigest()
    assert actual == expected
    return actual


def _run_plugin_cli(manifest_path: Path, work_in: Path, work_out: Path) -> subprocess.CompletedProcess[str]:
    manifest = load_plugin_manifest(manifest_path, check_compat=False)
    work_out.mkdir(parents=True, exist_ok=True)
    return subprocess.run(
        list(manifest["runtime"]["entrypoint"]),
        cwd=manifest_path.parent,
        env={**os.environ, "PIES_WORK_IN": str(work_in), "PIES_WORK_OUT": str(work_out)},
        capture_output=True,
        text=True,
        check=False,
    )

MARKET_ROOT = Path(__file__).resolve().parents[1]
PIES_MARKET_DIR = MARKET_ROOT / "pies_market"

_FORBIDDEN_MODULE_PREFIXES = (
    "iesplan",
    "fastapi",
    "sqlalchemy",
    "pydantic",
    "redis",
    "celery",
    "pies_job_runner",
)


def _copy_market(dest: Path) -> Path:
    return shutil.copytree(MARKET_ROOT, dest, ignore=shutil.ignore_patterns("dist", "__pycache__"))


def test_publishers_registry_and_zero_plaintext(tmp_path: Path) -> None:
    pub_file = MARKET_ROOT / "publishers.yaml"
    raw_text = pub_file.read_text(encoding="utf-8")
    assert "@" not in raw_text

    doc = load_strict_yaml(pub_file, label="publishers.yaml")
    validated = validate_publishers_registry(doc)
    assert validated["schema"] == "ies.publishers"
    assert validated["publishers"] == {}

    # Reserved 'ies' cannot be registered in publishers.yaml
    bad_reserved = _copy_market(tmp_path / "bad_pub_reserved")
    digest = compute_publisher_email_digest("ops@example.org", hmac_secret="test-secret")
    (bad_reserved / "publishers.yaml").write_text(
        (
            'schema: ies.publishers\nschema_version: "1.0.0"\n'
            f'publishers:\n  ies:\n    email_digest: "{digest}"\n    status: active\n'
        ),
        encoding="utf-8",
    )
    with pytest.raises(MarketError, match="Reserved publisher"):
        check_market_pr(bad_reserved)


def test_seed_market_pr_check_and_publisher_ownership_rules(tmp_path: Path) -> None:
    res = check_market_pr(MARKET_ROOT, docker_selftest=False)
    assert res["ok"] is True
    assert res["artifacts_checked"] == 25
    assert res["active_artifacts"] == 25
    assert res["delisted_artifacts"] == 0
    assert res["docker_tests_run"] == 0

    seed_dev_dir = MARKET_ROOT / "artifacts" / "ies" / "ies.device.solar_pv_sample" / "r2"
    seed_meta_text = (seed_dev_dir / "meta.yaml").read_text(encoding="utf-8").replace(
        "revision: 2", "revision: 1"
    )
    seed_yaml_text = (seed_dev_dir / "ies.device.solar_pv_sample.device.yaml").read_text(encoding="utf-8")

    # Active community publisher works when registered with explicit status: active
    digest = compute_publisher_email_digest("vendor@acme.org", hmac_secret="secret")
    active_market = _copy_market(tmp_path / "active_pub")
    (active_market / "publishers.yaml").write_text(
        (
            'schema: ies.publishers\nschema_version: "1.0.0"\n'
            f'publishers:\n  acme:\n    email_digest: "{digest}"\n    status: active\n'
        ),
        encoding="utf-8",
    )
    acme_dir = active_market / "artifacts" / "acme" / "acme.device.pump" / "r1"
    acme_dir.mkdir(parents=True)
    (acme_dir / "meta.yaml").write_text(
        seed_meta_text.replace("ies.device.solar_pv_sample", "acme.device.pump").replace(
            "publisher: ies", "publisher: acme"
        ),
        encoding="utf-8",
    )
    (acme_dir / "acme.device.pump.device.yaml").write_text(
        seed_yaml_text.replace("ies.device.solar_pv_sample", "acme.device.pump"),
        encoding="utf-8",
    )
    (acme_dir / "README.md").write_text("# ACME Pump\n", encoding="utf-8")
    assert check_market_pr(active_market)["artifacts_checked"] == 26

    # Missing status in publishers.yaml must be rejected (must not default to active)
    (active_market / "publishers.yaml").write_text(
        (
            'schema: ies.publishers\nschema_version: "1.0.0"\n'
            f'publishers:\n  acme:\n    email_digest: "{digest}"\n'
        ),
        encoding="utf-8",
    )
    with pytest.raises(MarketValidationError, match="explicit status='active'"):
        check_market_pr(active_market)

    # Suspended publisher rejected
    (active_market / "publishers.yaml").write_text(
        (
            'schema: ies.publishers\nschema_version: "1.0.0"\n'
            f'publishers:\n  acme:\n    email_digest: "{digest}"\n    status: suspended\n'
        ),
        encoding="utf-8",
    )
    with pytest.raises(MarketValidationError, match="explicit status='active'"):
        check_market_pr(active_market)

    # Unregistered publisher rejected
    (active_market / "publishers.yaml").write_text(
        'schema: ies.publishers\nschema_version: "1.0.0"\npublishers: {}\n',
        encoding="utf-8",
    )
    with pytest.raises(MarketValidationError, match="Unregistered publisher"):
        check_market_pr(active_market)

    # user.<ns>.* namespace rejected
    ns = generate_public_namespace()
    user_market = _copy_market(tmp_path / "user_ns_market")
    u_dir = user_market / "artifacts" / f"user.{ns}" / f"user.{ns}.device.pv" / "r1"
    u_dir.mkdir(parents=True)
    (u_dir / "meta.yaml").write_text(
        seed_meta_text.replace("ies.device.solar_pv_sample", f"user.{ns}.device.pv").replace(
            "publisher: ies", f"publisher: user.{ns}"
        ),
        encoding="utf-8",
    )
    (u_dir / f"user.{ns}.device.pv.device.yaml").write_text(
        seed_yaml_text.replace("ies.device.solar_pv_sample", f"user.{ns}.device.pv"),
        encoding="utf-8",
    )
    (u_dir / "README.md").write_text("# User PV\n", encoding="utf-8")
    with pytest.raises(MarketError, match="forbidden in public market"):
        check_market_pr(user_market)

    # Missing README.md, LICENSE, or tests directory rejected on plugins
    missing_targets = (
        "plugin/README.md",
        "plugin/LICENSE",
        "plugin/tests/minimal/expected",
    )
    for rel_remove in missing_targets:
        broken = _copy_market(tmp_path / f"broken_{Path(rel_remove).name}")
        target = broken / "artifacts/ies/ies.evaluator.sample_carbon/1.0.1" / rel_remove
        if target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink()
        with pytest.raises(MarketError):
            check_market_pr(broken)


def test_static_check_never_executes_untrusted_plugin_code(tmp_path: Path) -> None:
    mkt = _copy_market(tmp_path / "no_exec_market")
    sentinel = tmp_path / "executed.flag"
    eval_py = mkt / "artifacts/ies/ies.evaluator.sample_carbon/1.0.1/plugin/evaluate.py"
    eval_py.write_text(
        (
            "from pathlib import Path\n"
            f"Path({str(sentinel)!r}).write_text('ran', encoding='utf-8')\n"
            "def evaluate(ctx):\n"
            f"    Path({str(sentinel)!r}).write_text('ran_fn', encoding='utf-8')\n"
        ),
        encoding="utf-8",
    )
    summary = check_market_pr(mkt, docker_selftest=False)
    assert summary["ok"] is True
    assert summary["docker_tests_run"] == 0
    build_market_index(mkt, tmp_path / "dist_no_exec", generated_at="2026-11-28T00:00:00Z")
    assert not sentinel.exists()


def test_device_validator_ast_equations_and_forbidden_fields() -> None:
    seed_dev = (
        MARKET_ROOT / "artifacts/ies/ies.device.solar_pv_sample/r2/ies.device.solar_pv_sample.device.yaml"
    )
    parsed = validate_device_model_file(seed_dev, allow_user_namespace=False)
    assert parsed["device"]["id"] == "ies.device.solar_pv_sample"

    # Valid storage equations with ^ exponentiation, [t], [t-1], step_duration, and composite initial dims
    storage_doc = {
        "schema": "ies.device-model",
        "schema_version": "1.0.0",
        "device": {
            "id": "ies.device.storage_sample",
            "names": {"en-US": "Sample Storage"},
        },
        "properties": {
            "capacity_kwh": {"value": 100.0, "unit": "kWh"},
            "rated_power_kw": {"value": 50.0, "unit": "kW"},
            "reserve_hours": {"value": 1.0, "unit": "h"},
            "initial_soc": {"value": 0.5, "unit": "1"},
            "cop": {"value": 3.2, "unit": "1"},
            "flow_limit": {"value": 10.0, "unit": "千m³/h"},
            "energy_intensity": {"value": 120.0, "unit": "kWh/m²/a"},
            "kelvin_rate": {"value": 1.0, "unit": "K/h"},
            "label_tag": {"value": "lithium", "unit": "1"},
        },
        "interfaces": {
            "electricity": {
                "type": "bidirectional",
                "carrier": "electricity",
                "unit": "kW",
                "valid_range": {"minimum": None, "maximum": None},
            },
            "heat_out": {
                "type": "out",
                "carrier": "heat",
                "unit": "kW",
                "valid_range": {"minimum": None, "maximum": None},
            },
        },
        "equations": {
            "variables": {
                "stored_energy": {
                    "unit": "kWh",
                    "initial": {"expression": "initial_soc * capacity_kwh"},
                },
                "power_headroom": {
                    "unit": "kWh",
                    "initial": {"expression": "rated_power_kw * reserve_hours"},
                },
                "direct_energy": {
                    "unit": "kWh",
                    "initial": {"property_ref": "capacity_kwh"},
                },
                "charge": {
                    "unit": "kW",
                    "valid_range": {"minimum": 0, "maximum": {"property_ref": "rated_power_kw"}},
                },
                "discharge": {"unit": "kW"},
            },
            "relations": [
                {"id": "power_balance", "expression": "electricity[t] = discharge[t] - charge[t]"},
                {"id": "exclusivity", "expression": "charge[t] * discharge[t] = 0"},
                {
                    "id": "cop_constraint",
                    "expression": "cop * electricity[t] = heat_out[t]",
                },
                {
                    "id": "quadratic_loss",
                    "expression": "power_headroom[t] = ((charge[t] / rated_power_kw) ^ 2) * capacity_kwh",
                },
                {
                    "id": "soc_step",
                    "expression": (
                        "stored_energy[t] = stored_energy[t-1] + "
                        "(charge[t] - discharge[t]) * step_duration"
                    ),
                },
            ],
        },
    }
    assert validate_device_model_mapping(storage_doc)["device"]["id"] == "ies.device.storage_sample"

    # Rejects template inputs in published market device YAML
    with_inputs = {**parsed, "inputs": {"rated_capacity_kwp": {"type": "number", "unit": "kWp"}}}
    with pytest.raises(MarketValidationError, match="inputs"):
        validate_device_model_mapping(with_inputs)

    # Rejects missing required fields and invalid namespace
    bad_missing_eq = {k: v for k, v in parsed.items() if k != "equations"}
    with pytest.raises(MarketValidationError, match="equations"):
        validate_device_model_mapping(bad_missing_eq)

    # Rejects source/mode on interfaces
    bad_iface = {
        **parsed,
        "interfaces": {
            **parsed["interfaces"],
            "solar_irradiance": {
                "type": "predefined",
                "carrier": "solar",
                "unit": "W/m2",
                "valid_range": {"minimum": 0, "maximum": 2000},
                "source": "constant",
            },
        },
    }
    with pytest.raises(MarketValidationError, match="Additional properties"):
        validate_device_model_mapping(bad_iface)

    # Implicit omitted type and explicit 'blind' are allowed; empty valid_range is rejected
    blind_doc = {
        **parsed,
        "interfaces": {
            "implicit_iface": {
                "carrier": "heat",
                "unit": "kW",
                "valid_range": {"minimum": 0, "maximum": None},
            },
            "explicit_blind": {
                "type": "blind",
                "carrier": "electricity",
                "unit": "kW",
                "valid_range": {"minimum": None, "maximum": 100},
            },
        },
    }
    assert validate_device_model_mapping(blind_doc)["device"]["id"] == parsed["device"]["id"]
    bad_range_doc = {
        **parsed,
        "interfaces": {
            "missing_minmax": {"carrier": "heat", "unit": "kW", "valid_range": {}},
        },
    }
    with pytest.raises(MarketValidationError, match="minimum"):
        validate_device_model_mapping(bad_range_doc)

    # Shared canonical schema permits null property valid_range and enforces equation initial oneOf.
    from copy import deepcopy

    null_prop_range = deepcopy(parsed)
    first_prop = next(iter(null_prop_range["properties"].values()))
    first_prop["valid_range"] = None
    assert validate_device_model_mapping(null_prop_range)["device"]["id"] == parsed["device"]["id"]

    bad_initial = deepcopy(storage_doc)
    bad_initial["equations"]["variables"]["stored_energy"]["initial"] = {"foo": "bar"}
    with pytest.raises(MarketValidationError):
        validate_device_model_mapping(bad_initial)


def test_docker_selftest_builds_requirements_sets_limits_and_cleans_on_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mkt = _copy_market(tmp_path / "req_mkt")
    for other in (mkt / "artifacts/ies").iterdir():
        if other.name != "ies.evaluator.sample_carbon":
            shutil.rmtree(other)
    plugin_dir = mkt / "artifacts/ies/ies.evaluator.sample_carbon/1.0.1/plugin"
    (plugin_dir / "requirements.txt").write_text("jsonschema>=4.0\n", encoding="utf-8")
    plugin_yaml = plugin_dir / "plugin.yaml"
    plugin_yaml.write_text(
        plugin_yaml.read_text(encoding="utf-8").replace(
            '  python: "3.12"',
            '  python: "3.12"\n  requirements: requirements.txt',
        ),
        encoding="utf-8",
    )

    calls: list[tuple[list[str], int | None]] = []

    def fake_run(cmd: list[str], **kwargs: object) -> SimpleNamespace:
        timeout_arg = kwargs.get("timeout")
        calls.append((list(cmd), int(timeout_arg) if isinstance(timeout_arg, (int, float)) else None))
        if cmd[:2] == ["docker", "run"]:
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=int(timeout_arg or 60))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setenv("PIES_PLUGIN_BASE_IMAGE", "custom-base:1.2.0")

    with pytest.raises(MarketValidationError, match="timed out after 60s"):
        check_market_pr(mkt, docker_selftest=True)

    build_cmds = [c for c, _ in calls if c[:2] == ["docker", "build"]]
    run_cmds = [(c, t) for c, t in calls if c[:2] == ["docker", "run"]]
    rm_cmds = [c for c, _ in calls if c[:3] == ["docker", "rm", "-f"]]
    rmi_cmds = [c for c, _ in calls if c[:3] == ["docker", "rmi", "-f"]]

    assert len(build_cmds) == 1
    assert "--rm" in build_cmds[0]
    ephemeral_tag = build_cmds[0][build_cmds[0].index("-t") + 1]
    assert ephemeral_tag.startswith("pies-market-st-")

    assert len(run_cmds) == 1
    run_cmd, run_timeout = run_cmds[0]
    assert run_timeout == 60
    assert "--network=none" in run_cmd
    assert "--read-only" in run_cmd
    assert "--cpus" in run_cmd and "--memory" in run_cmd and "--pids-limit" in run_cmd
    assert ephemeral_tag in run_cmd
    container_name = run_cmd[run_cmd.index("--name") + 1]

    assert rm_cmds == [["docker", "rm", "-f", container_name]]
    assert rmi_cmds == [["docker", "rmi", "-f", ephemeral_tag]]


def test_build_index_deterministic_sha256_and_delisted_exclusion(tmp_path: Path) -> None:
    dist1 = tmp_path / "dist1"
    dist2 = tmp_path / "dist2"
    ts = "2026-11-28T00:00:00Z"

    idx1 = build_market_index(MARKET_ROOT, dist1, generated_at=ts)
    idx2 = build_market_index(MARKET_ROOT, dist2, generated_at=ts)

    assert validate_market_index(idx1) == idx2
    assert (dist1 / "index.json").read_bytes() == (dist2 / "index.json").read_bytes()
    assert len(idx1["artifacts"]) == 25

    expected_official_ids = {
        "ies.device.solar_pv_sample",
        "ies.device.chp",
        "ies.device.thermal_storage",
        "ies.device.absorption_chiller",
        "ies.device.wind_turbine",
        "ies.predictor.naive",
        "ies.predictor.seasonal_joint",
        "ies.generator.highs_milp",
        "ies.solver.highs",
        "ies.solver.highspy_ref",
        "ies.algorithm.economic_dispatch",
        "ies.evaluator.finance",
        "ies.evaluator.sample_carbon",
        "ies.evaluator.carbon_reliability",
    }
    by_id = {entry["id"]: entry for entry in idx1["artifacts"]}
    from pies_market.official_suite import OFFICIAL_DEVICE_MODEL_IDS

    expected_official_ids.update(OFFICIAL_DEVICE_MODEL_IDS)
    assert set(by_id) == expected_official_ids
    assert by_id["ies.evaluator.sample_carbon"]["consumes"] == ["ies.engineering-solution@1.0.0"]
    assert by_id["ies.evaluator.sample_carbon"]["produces"] == ["ies.evaluation-report@1.0.0"]
    assert by_id["ies.predictor.seasonal_joint"]["consumes"] == ["ies.stage-input@1.0.0"]
    assert by_id["ies.predictor.seasonal_joint"]["produces"] == ["ies.prediction-output@1.0.0"]
    assert by_id["ies.solver.highspy_ref"]["consumes"] == ["ies.solver-bundle.mps@1.0.0"]
    assert by_id["ies.solver.highspy_ref"]["produces"] == ["ies.primal-solution@1.0.0"]
    assert by_id["ies.algorithm.economic_dispatch"]["consumes"] == ["ies.stage-input@1.0.0"]
    assert by_id["ies.algorithm.economic_dispatch"]["produces"] == ["ies.engineering-solution@1.0.0"]
    assert by_id["ies.evaluator.carbon_reliability"]["consumes"] == ["ies.engineering-solution@1.0.0"]
    assert by_id["ies.evaluator.carbon_reliability"]["produces"] == ["ies.evaluation-report@1.0.0"]

    for entry in idx1["artifacts"]:
        pkg_file = dist1 / entry["url"]
        assert pkg_file.is_file()
        assert verify_external_sha256(pkg_file, entry["sha256"], required=True) == entry["sha256"]
        assert pkg_file.stat().st_size == entry["size_bytes"]
        if "readme_url" in entry:
            assert (dist1 / entry["readme_url"]).is_file()

    # Delisted artifact must be excluded and stale children in out_dir cleaned safely
    delisted_market = _copy_market(tmp_path / "delisted_market")
    dev_meta = delisted_market / "artifacts/ies/ies.device.solar_pv_sample/r2/meta.yaml"
    dev_meta.write_text(
        dev_meta.read_text(encoding="utf-8").replace("delisted: false", "delisted: true"),
        encoding="utf-8",
    )
    assert check_market_pr(delisted_market)["delisted_artifacts"] == 1
    dist_delisted = tmp_path / "dist_delisted"
    (dist_delisted / "stale_dir").mkdir(parents=True)
    (dist_delisted / "stale_dir" / "old.txt").write_text("stale", encoding="utf-8")
    (dist_delisted / "stale_file.txt").write_text("stale", encoding="utf-8")
    delisted_idx = build_market_index(delisted_market, dist_delisted, generated_at=ts)
    assert not (dist_delisted / "stale_dir").exists()
    assert not (dist_delisted / "stale_file.txt").exists()
    assert sorted(a["id"] for a in delisted_idx["artifacts"]) == sorted(
        expected_official_ids - {"ies.device.solar_pv_sample"}
    )
    assert not (dist_delisted / "artifacts/ies.device.solar_pv_sample-r2.device.yaml").exists()


def test_zero_iesplan_backend_imports() -> None:
    py_files = sorted(PIES_MARKET_DIR.rglob("*.py"))
    assert py_files
    for py_file in py_files:
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".", 1)[0]
                    assert root not in _FORBIDDEN_MODULE_PREFIXES, f"{py_file} imports {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                root = node.module.split(".", 1)[0]
                assert root not in _FORBIDDEN_MODULE_PREFIXES, f"{py_file} imports {node.module}"


def test_cli_check_pr_and_build_index(tmp_path: Path) -> None:
    chk = subprocess.run(
        [sys.executable, "-m", "pies_market.check_pr", "--market-root", str(MARKET_ROOT), "--json"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert chk.returncode == 0, chk.stderr
    assert json.loads(chk.stdout)["artifacts_checked"] == 25

    out_dir = tmp_path / "cli_dist"
    bld = subprocess.run(
        [
            sys.executable,
            "-m",
            "pies_market.build_index",
            "--market-root",
            str(MARKET_ROOT),
            "--out-dir",
            str(out_dir),
            "--generated-at",
            "2026-11-28T00:00:00Z",
            "--json",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert bld.returncode == 0, bld.stderr
    assert json.loads(bld.stdout)["artifact_count"] == 25
    assert (out_dir / "index.json").is_file()


@pytest.mark.skipif(
    os.environ.get("PIES_RUN_DOCKER_TESTS") != "1",
    reason="Real Docker --network=none self-test requires PIES_RUN_DOCKER_TESTS=1",
)
def test_real_docker_network_none_selftest(tmp_path: Path) -> None:
    summary = check_market_pr(MARKET_ROOT, docker_selftest=True)
    assert summary["ok"] is True
    assert summary["docker_tests_run"] == 10

    # Real Docker timeout cleanup: sleeping plugin with timeout_seconds=1 is forcibly removed
    slow_mkt = _copy_market(tmp_path / "slow_mkt")
    plugin_dir = slow_mkt / "artifacts/ies/ies.evaluator.sample_carbon/1.0.1/plugin"
    (plugin_dir / "evaluate.py").write_text(
        "import time\ntime.sleep(10)\n",
        encoding="utf-8",
    )
    pyaml = plugin_dir / "plugin.yaml"
    pyaml.write_text(
        pyaml.read_text(encoding="utf-8").replace("timeout_seconds: 60", "timeout_seconds: 1"),
        encoding="utf-8",
    )
    with pytest.raises(MarketValidationError, match="timed out after 1s"):
        check_market_pr(slow_mkt, docker_selftest=True)


def test_reference_plugin_boundary_and_clean_fixture_paths(tmp_path: Path) -> None:
    # 1) Never place fixtures under gitignored 'data/' subdirectories inside market/artifacts/
    data_dirs = [p for p in (MARKET_ROOT / "artifacts").rglob("data") if p.is_dir()]
    assert data_dirs == []

    # 2) economic_dispatch consumes FrozenSeriesInputs and rejects missing assembly inputs
    algo_manifest = MARKET_ROOT / "artifacts/ies/ies.algorithm.economic_dispatch/1.0.1/plugin/plugin.yaml"
    bad_in = tmp_path / "algo_bad_in"
    bad_in.mkdir()
    (bad_in / "request.json").write_text(json.dumps({"parameters": {}}), encoding="utf-8")
    bad_proc = _run_plugin_cli(algo_manifest, bad_in, tmp_path / "algo_bad_out")
    assert bad_proc.returncode != 0
    assert "artifact.canonical_text" in bad_proc.stderr

    frozen_in = tmp_path / "algo_frozen_in"
    (frozen_in / "objects").mkdir(parents=True)
    (frozen_in / "objects/obj-load").write_text(
        "step,electricity_demand\n0,100\n1,200\n2,300\n", encoding="utf-8"
    )
    assembly_doc = {
        "schema": "ies.assembly",
        "schema_version": "1.0.0",
        "assembly": {"id": "frozen_test"},
        "project_baseline": {"resolution": "1h", "start_year": 2026},
        "devices": {
            "my_chp": {
                "definition": {"id": "ies.device.chp"},
                "properties": {"rated_electric_kw": {"value": 500, "unit": "kW"}},
                "predefined_interfaces": {},
            },
            "my_grid": {
                "definition": {"id": "ies.device.grid_connection"},
                "properties": {"max_import_power_kw": {"value": 1000, "unit": "kW"}},
                "predefined_interfaces": {},
            },
            "my_load": {
                "definition": {"id": "ies.device.electric_load"},
                "properties": {"peak_power_kw": {"value": 500, "unit": "kW"}},
                "predefined_interfaces": {
                    "electricity_demand": {"mode": "data_repeat", "content": {"object_id": "obj-load"}}
                },
            },
        },
        "planning": {
            "variables": {
                "chp_cap": {
                    "device_ref": "my_chp",
                    "parameter": "rated_electric_kw",
                    "lower_bound": "0",
                    "upper_bound": "500",
                    "unit": "kW",
                }
            },
            "construction_units": {
                "u_chp": {
                    "device_ref": "my_chp",
                    "mode": "optional",
                    "scales": {
                        "chp_cap": {"active_lower_bound": "0", "active_upper_bound": "500"}
                    },
                }
            },
        },
    }
    (frozen_in / "request.json").write_text(
        json.dumps(
            {
                "artifact": {"canonical_text": json.dumps(assembly_doc), "receipt": {}},
                "device_models": {},
                "evaluation": {"operation_years": 1},
                "frozen_series_inputs": {"fixed_resources": {"obj-load": "objects/obj-load"}},
                "parameters": {"max_iterations": 8, "tolerance": 0.01},
            }
        ),
        encoding="utf-8",
    )
    frozen_out = tmp_path / "algo_frozen_out"
    frozen_proc = _run_plugin_cli(algo_manifest, frozen_in, frozen_out)
    assert frozen_proc.returncode == 0, frozen_proc.stderr
    sol = json.loads((frozen_out / "solution.json").read_text(encoding="utf-8"))
    assert "my_chp__electric_out" in sol["series"]
    assert "my_grid__electricity_import" in sol["series"]
    assert "my_load__electricity_in" in sol["series"]
    assert len(sol["series"]["my_load__electricity_in"]["values"]) == 8760
    assert sol["construction_units"][0]["instance_id"] == "my_chp"

    # 3) carbon_reliability ignores arbitrary instance-name substrings & reports null when no demand bound
    eval_manifest = MARKET_ROOT / "artifacts/ies/ies.evaluator.carbon_reliability/1.0.1/plugin/plugin.yaml"
    eval_in = tmp_path / "eval_unbound_in"
    eval_in.mkdir()
    (eval_in / "request.json").write_text(json.dumps({"parameters": {}}), encoding="utf-8")
    (eval_in / "solution.json").write_text(
        json.dumps(
            {
                "schema": "ies.engineering-solution",
                "schema_version": "1.0.0",
                "solver_summary": {
                    "termination_reason": "optimal",
                    "math_status": "solved",
                    "has_feasible_solution": True,
                    "objective_value": 50.0,
                    "objective_unit": "CNY",
                    "best_bound": 50.0,
                    "relative_gap": 0.0,
                },
                "construction_units": [],
                "series": {
                    "wind_named_chp__electric_out": {
                        "instance_id": "wind_named_chp",
                        "variable_id": "electric_out",
                        "unit": "kW",
                        "values": [100.0, 100.0],
                    },
                    "load_named_chiller__electricity_in": {
                        "instance_id": "load_named_chiller",
                        "variable_id": "electricity_in",
                        "unit": "kW",
                        "values": [50.0, 50.0],
                    },
                },
                "system_series": {},
            }
        ),
        encoding="utf-8",
    )
    eval_out = tmp_path / "eval_unbound_out"
    eval_proc = _run_plugin_cli(eval_manifest, eval_in, eval_out)
    assert eval_proc.returncode == 0, eval_proc.stderr
    rep = json.loads((eval_out / "evaluation_report.json").read_text(encoding="utf-8"))
    by_metric = {m["id"]: m["value"] for m in rep["metrics"]}
    assert by_metric["supply_reliability_pct"] is None
    assert by_metric["renewable_share_pct"] == 0.0


def test_official_suite_bundle_and_export_and_inject_guard(tmp_path: Path) -> None:
    from pies_market import (
        OFFICIAL_STAGE_PLUGIN_IDS,
        build_official_suite_bundle,
        export_official_artifacts,
    )
    from pies_market.official_suite import OFFICIAL_DEVICE_MODEL_IDS

    # 1) Offline official suite bundle is deterministic and self-contained (injects _ies_shared/)
    suite1 = tmp_path / "suite1"
    suite2 = tmp_path / "suite2"
    m1 = build_official_suite_bundle(MARKET_ROOT, suite1)
    m2 = build_official_suite_bundle(MARKET_ROOT, suite2)
    assert m1 == m2
    expected_suite_ids = set(OFFICIAL_STAGE_PLUGIN_IDS + OFFICIAL_DEVICE_MODEL_IDS)
    assert {item["id"] for item in m1["artifacts"]} == expected_suite_ids
    for item in m1["artifacts"]:
        pkg = suite1 / item["file"]
        assert pkg.read_bytes() == (suite2 / item["file"]).read_bytes()
        if item["kind"] == "device_model":
            assert item["revision"] == 2
            model = load_strict_yaml(pkg, label=pkg.name)
            for entry in (*model["properties"].values(), *model["interfaces"].values()):
                semantics = entry["engineering_semantics"]
                assert set(semantics["description"]) == {"zh-CN", "en-US"}

    # 2) One-way export produces a standalone market repo with no official_inject.yaml
    #    and preserves existing community publisher directories untouched
    target_repo = tmp_path / "standalone_market"
    summary = export_official_artifacts(MARKET_ROOT, target_repo, verify=True, docker_selftest=False)
    assert summary["ok"] is True
    assert summary["exported_count"] == 25
    assert list((target_repo / "artifacts" / "ies").rglob("official_inject.yaml")) == []
    assert (
        target_repo / "artifacts/ies/ies.generator.highs_milp/1.0.1/plugin/_ies_shared/finance_rules.py"
    ).is_file()
    assert (
        target_repo / "artifacts/ies/ies.evaluator.finance/1.0.0/plugin/_ies_shared/finance_rules.py"
    ).is_file()

    (target_repo / "artifacts" / "acme" / "acme.device.keep" / "r1").mkdir(parents=True)
    keep_marker = target_repo / "artifacts" / "acme" / "acme.device.keep" / "r1" / "keep.txt"
    keep_marker.write_text("community-preserved\n", encoding="utf-8")
    prior_release = target_repo / "artifacts/ies/ies.device.pv/r1"
    prior_release.mkdir()
    prior_marker = prior_release / "README.md"
    prior_marker.write_text("previous revision\n", encoding="utf-8")
    summary2 = export_official_artifacts(MARKET_ROOT, target_repo, verify=False, docker_selftest=False)
    assert summary2["ok"] is True
    assert keep_marker.read_text(encoding="utf-8") == "community-preserved\n"
    assert prior_marker.read_text(encoding="utf-8") == "previous revision\n"

    # 3) Non-official publisher must NOT be allowed to use official_inject.yaml
    digest = compute_publisher_email_digest("vendor@acme.org", hmac_secret="secret")
    bad_mkt = _copy_market(tmp_path / "bad_inject_mkt")
    (bad_mkt / "publishers.yaml").write_text(
        (
            'schema: ies.publishers\nschema_version: "1.0.0"\n'
            f'publishers:\n  acme:\n    email_digest: "{digest}"\n    status: active\n'
        ),
        encoding="utf-8",
    )
    src_eval = bad_mkt / "artifacts/ies/ies.evaluator.sample_carbon/1.0.1"
    acme_art = bad_mkt / "artifacts/acme/acme.evaluator.evil/1.0.1"
    shutil.copytree(src_eval, acme_art)
    (acme_art / "meta.yaml").write_text(
        (acme_art / "meta.yaml")
        .read_text(encoding="utf-8")
        .replace("ies.evaluator.sample_carbon", "acme.evaluator.evil")
        .replace("publisher: ies", "publisher: acme")
        .replace("scope: official", "scope: community"),
        encoding="utf-8",
    )
    (acme_art / "plugin/plugin.yaml").write_text(
        (acme_art / "plugin/plugin.yaml")
        .read_text(encoding="utf-8")
        .replace("ies.evaluator.sample_carbon", "acme.evaluator.evil"),
        encoding="utf-8",
    )
    (acme_art / "official_inject.yaml").write_text(
        "schema: ies.official-inject\n"
        'schema_version: "1.0.0"\n'
        "source: official_shared/ies_official_compute\n"
        "target: _ies_shared\n"
        "files:\n"
        "  - errors.py\n",
        encoding="utf-8",
    )
    with pytest.raises(MarketValidationError, match="official_inject.yaml is only permitted"):
        check_market_pr(bad_mkt, docker_selftest=False)


def test_market_plugin_schema_enforces_consumes_produces_and_single_evaluator_output(
    tmp_path: Path,
) -> None:
    """Market validation enforces the same required consumes/produces and single-output evaluator rules."""
    from pies_market._contracts import MarketError, validate_plugin_package

    base_dir = tmp_path / "plugin"
    base_dir.mkdir()
    (base_dir / "main.py").write_text("print('ok')\n", encoding="utf-8")
    (base_dir / "README.md").write_text("# Test\n", encoding="utf-8")
    (base_dir / "LICENSE").write_text("MPL-2.0\n", encoding="utf-8")
    (base_dir / "in").mkdir()
    (base_dir / "expected").mkdir()
    (base_dir / "expected" / "evaluation_report.json").write_text("{}\n", encoding="utf-8")

    # 1. Missing produces fails schema validation.
    (base_dir / "plugin.yaml").write_text(
        "schema: ies.algorithm-plugin\n"
        'schema_version: "1.0.0"\n'
        "plugin_id: acme.evaluator.missing_prod\n"
        'version: "1.0.0"\n'
        "kind: evaluator\n"
        "name:\n  en_us: Missing Produces\n"
        "description: Missing produces test\n"
        "license: MPL-2.0\n"
        "compatibility:\n  pies: '>=1.3.0,<2.0.0'\n"
        "consumes:\n  - ies.engineering-solution@1.0.0\n"
        "outputs:\n  - metrics\n"
        "runtime:\n  entrypoint: ['python3', 'main.py']\n"
        "parameters_schema:\n  type: object\n  additionalProperties: false\n  properties: {}\n"
        "resources:\n"
        "  default: {cpu: 1, memory_mb: 256, timeout_seconds: 60, process_limit: 8}\n"
        "  maximum: {cpu: 2, memory_mb: 512, timeout_seconds: 120, process_limit: 16}\n"
        "tests:\n  - {id: t1, in: in, expected: expected}\n",
        encoding="utf-8",
    )
    with pytest.raises(MarketError, match="produces"):
        validate_plugin_package(base_dir, require_market_fields=True)

    # 2. Evaluator declaring both financial-evaluation and evaluation-report is rejected.
    (base_dir / "plugin.yaml").write_text(
        (base_dir / "plugin.yaml").read_text(encoding="utf-8")
        + "produces:\n"
        "  - ies.financial-evaluation@1.0.0\n"
        "  - ies.evaluation-report@1.0.0\n",
        encoding="utf-8",
    )
    with pytest.raises(MarketError):
        validate_plugin_package(base_dir, require_market_fields=True)

