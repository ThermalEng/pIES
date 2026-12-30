"""Unit and Docker integration tests for standalone pIES Market (`pies_market`)."""

from __future__ import annotations

import ast
import hashlib
import json
import os
import secrets
import shutil
import subprocess
import sys
import zipfile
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
    CURRENT_PIES_VERSION,
    MarketError,
    check_version_constraint,
    load_contract_schema,
    load_plugin_manifest,
    load_safe_yaml,
    validate_publishers_registry,
)

_NS_ALPHABET = "0123456789abcdefghjkmnpqrstvwxyz"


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


def test_publishers_registry_public_email_and_reserved_rules(tmp_path: Path) -> None:
    pub_file = MARKET_ROOT / "publishers.yaml"
    doc = load_strict_yaml(pub_file, label="publishers.yaml")
    validated = validate_publishers_registry(doc)
    assert validated["schema"] == "ies.publishers"
    assert validated["publishers"] == {}

    # Official 'ies' may optionally register a public contact entry (with or without email)
    ies_contact = _copy_market(tmp_path / "ies_contact")
    (ies_contact / "publishers.yaml").write_text(
        (
            'schema: ies.publishers\nschema_version: "1.0.0"\n'
            'publishers:\n  ies:\n    email: "market@ies-official.org"\n    status: active\n'
        ),
        encoding="utf-8",
    )
    assert check_market_pr(ies_contact)["ok"] is True
    idx = build_market_index(ies_contact, tmp_path / "dist_ies_contact", generated_at="2026-12-04T00:00:00Z")
    assert validate_market_index(idx)
    assert all(item.get("maintainer_email") == "market@ies-official.org" for item in idx["artifacts"])

    # Reserved non-official prefixes (e.g. 'admin') cannot be registered in publishers.yaml
    bad_reserved = _copy_market(tmp_path / "bad_pub_reserved")
    (bad_reserved / "publishers.yaml").write_text(
        (
            'schema: ies.publishers\nschema_version: "1.0.0"\n'
            'publishers:\n  admin:\n    email: "ops@example.org"\n    status: active\n'
        ),
        encoding="utf-8",
    )
    with pytest.raises(MarketError, match="Reserved publisher"):
        check_market_pr(bad_reserved)

    # Third-party publisher must use normalized lowercase email
    bad_upper = _copy_market(tmp_path / "bad_pub_upper")
    (bad_upper / "publishers.yaml").write_text(
        (
            'schema: ies.publishers\nschema_version: "1.0.0"\n'
            'publishers:\n  acme:\n    email: "Ops@Example.ORG"\n    status: active\n'
        ),
        encoding="utf-8",
    )
    with pytest.raises(MarketError, match="normalized lowercase"):
        check_market_pr(bad_upper)


def test_seed_market_pr_check_and_publisher_ownership_rules(tmp_path: Path) -> None:
    res = check_market_pr(MARKET_ROOT, docker_selftest=False)
    assert res["ok"] is True
    assert res["artifacts_checked"] == 82
    assert res["active_artifacts"] == 43
    assert res["delisted_artifacts"] == 39
    assert res["docker_tests_run"] == 0

    seed_dev_dir = MARKET_ROOT / "artifacts" / "ies" / "ies.device.solar_pv_sample" / "r4"
    seed_meta_text = (seed_dev_dir / "meta.yaml").read_text(encoding="utf-8").replace(
        "revision: 4", "revision: 1"
    )
    seed_yaml_text = (seed_dev_dir / "ies.device.solar_pv_sample.device.yaml").read_text(encoding="utf-8")

    # Active community publisher works when registered with explicit status: active and email
    active_market = _copy_market(tmp_path / "active_pub")
    (active_market / "publishers.yaml").write_text(
        (
            'schema: ies.publishers\nschema_version: "1.0.0"\n'
            'publishers:\n  acme:\n    email: "vendor@acme.org"\n    status: active\n'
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
    assert check_market_pr(active_market)["artifacts_checked"] == 83
    built = build_market_index(active_market, tmp_path / "dist_acme", generated_at="2026-12-04T00:00:00Z")
    acme_items = [a for a in built["artifacts"] if a["id"] == "acme.device.pump"]
    assert len(acme_items) == 1 and acme_items[0]["maintainer_email"] == "vendor@acme.org"
    ies_items = [a for a in built["artifacts"] if a["publisher"] == "ies"]
    assert ies_items and all("maintainer_email" not in a for a in ies_items)

    # Missing status in publishers.yaml must be rejected (must not default to active)
    (active_market / "publishers.yaml").write_text(
        (
            'schema: ies.publishers\nschema_version: "1.0.0"\n'
            'publishers:\n  acme:\n    email: "vendor@acme.org"\n'
        ),
        encoding="utf-8",
    )
    with pytest.raises(MarketError, match="status"):
        check_market_pr(active_market)

    # Suspended publisher does NOT break full-repo scan or historical market build
    (active_market / "publishers.yaml").write_text(
        (
            'schema: ies.publishers\nschema_version: "1.0.0"\n'
            'publishers:\n  acme:\n    email: "vendor@acme.org"\n    status: suspended\n'
        ),
        encoding="utf-8",
    )
    assert check_market_pr(active_market)["artifacts_checked"] == 83
    suspended_idx = build_market_index(
        active_market, tmp_path / "dist_suspended", generated_at="2026-12-04T00:00:00Z"
    )
    assert any(a["id"] == "acme.device.pump" for a in suspended_idx["artifacts"])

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
        target = broken / "artifacts/ies/ies.evaluator.sample_carbon/1.3.0" / rel_remove
        if target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink()
        with pytest.raises(MarketError):
            check_market_pr(broken)


def test_static_check_never_executes_untrusted_plugin_code(tmp_path: Path) -> None:
    mkt = _copy_market(tmp_path / "no_exec_market")
    sentinel = tmp_path / "executed.flag"
    eval_py = mkt / "artifacts/ies/ies.evaluator.sample_carbon/1.3.0/plugin/evaluate.py"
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
        MARKET_ROOT / "artifacts/ies/ies.device.solar_pv_sample/r4/ies.device.solar_pv_sample.device.yaml"
    )
    parsed = validate_device_model_file(seed_dev, allow_user_namespace=False)
    assert parsed["device"]["id"] == "ies.device.solar_pv_sample"
    parsed_no_predef = {**parsed, "predefined_interfaces": {}}

    # Standalone device.yaml mapping must reject non-constant predefined_interfaces (e.g., data_full/path)
    with_path_binding = {
        **parsed,
        "predefined_interfaces": {
            "solar_irradiance": {"mode": "data_full", "path": "data/solar.data.csv"}
        },
    }
    with pytest.raises(MarketValidationError, match="predefined_interfaces"):
        validate_device_model_mapping(with_path_binding)

    # Valid storage equations with ^ exponentiation, [t], [t-1], step_duration, and composite initial dims
    storage_doc = {
        "schema": "ies.device-model",
        "schema_version": "1.0.0",
        "device": {
            "id": "ies.device.storage_sample",
            "category": "storage",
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
    with_inputs = {**parsed_no_predef, "inputs": {"rated_capacity_kwp": {"type": "number", "unit": "kWp"}}}
    with pytest.raises(MarketValidationError, match="inputs"):
        validate_device_model_mapping(with_inputs)

    # Rejects missing required fields and invalid namespace
    bad_missing_eq = {k: v for k, v in parsed_no_predef.items() if k != "equations"}
    with pytest.raises(MarketValidationError, match="equations"):
        validate_device_model_mapping(bad_missing_eq)

    # Rejects source/mode on interfaces
    bad_iface = {
        **parsed_no_predef,
        "interfaces": {
            **parsed_no_predef["interfaces"],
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
        **parsed_no_predef,
        "interfaces": {
            **parsed_no_predef["interfaces"],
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
        **parsed_no_predef,
        "interfaces": {
            "missing_minmax": {"carrier": "heat", "unit": "kW", "valid_range": {}},
        },
    }
    with pytest.raises(MarketValidationError, match="minimum"):
        validate_device_model_mapping(bad_range_doc)

    # Shared canonical schema permits null property valid_range and enforces equation initial oneOf.
    from copy import deepcopy

    null_prop_range = deepcopy(parsed_no_predef)
    first_prop = next(iter(null_prop_range["properties"].values()))
    first_prop["valid_range"] = None
    assert validate_device_model_mapping(null_prop_range)["device"]["id"] == parsed["device"]["id"]

    bad_initial = deepcopy(storage_doc)
    bad_initial["equations"]["variables"]["stored_energy"]["initial"] = {"foo": "bar"}
    with pytest.raises(MarketValidationError):
        validate_device_model_mapping(bad_initial)


def test_official_r4_sizing_properties_have_unbounded_maximum() -> None:
    r4_files = sorted((MARKET_ROOT / "artifacts" / "ies").glob("*/r4/*.device.yaml"))
    assert len(r4_files) == 16
    sizing_props: list[tuple[str, str]] = []
    for path in r4_files:
        doc = validate_device_model_file(path, allow_user_namespace=False)
        device_id = doc["device"]["id"]
        for prop_name, prop in doc["properties"].items():
            if prop.get("role") == "sizing":
                sizing_props.append((device_id, prop_name))
                vr = prop["valid_range"]
                assert vr["minimum"] == 0, f"{device_id}.{prop_name} minimum={vr['minimum']}"
                assert vr["maximum"] is None, f"{device_id}.{prop_name} maximum={vr['maximum']}"
    assert len(sizing_props) == 18


def test_docker_selftest_builds_requirements_sets_limits_and_cleans_on_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mkt = _copy_market(tmp_path / "req_mkt")
    for other in (mkt / "artifacts/ies").iterdir():
        if other.name != "ies.evaluator.sample_carbon":
            shutil.rmtree(other)
    plugin_dir = mkt / "artifacts/ies/ies.evaluator.sample_carbon/1.3.0/plugin"
    (plugin_dir / "requirements.txt").write_text("jsonschema>=4.0\n", encoding="utf-8")
    plugin_yaml = plugin_dir / "plugin.yaml"
    manifest = load_strict_yaml(plugin_yaml, label=plugin_yaml.name)
    manifest["runtime"]["requirements"] = "requirements.txt"
    plugin_yaml.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")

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
    assert len(idx1["artifacts"]) == 43
    assert CURRENT_PIES_VERSION == "2.2.0"

    expected_official_ids = {
        "ies.device.solar_pv_sample",
        "ies.device.chp",
        "ies.device.thermal_storage",
        "ies.device.absorption_chiller",
        "ies.device.wind_turbine",
        "ies.device.pumped_pipe",
        "ies.device.waste_heat_pump",
        "ies.device.steam_prv",
        "ies.device.ice_storage_chiller",
        "ies.device.ev_charging_load",
        "ies.device.buffered_process_load",
        "ies.device.curtailable_critical_load",
        "ies.data_generator.sample_load",
        "ies.data_generator.tou_tariff",
        "ies.data_generator.monthly_tou",
        "ies.data_generator.naive",
        "ies.data_generator.seasonal_joint",
        "ies.data_generator.resample",
        "ies.data_generator.formula",
        "ies.generator.milp",
        "ies.solver.highs",
        "ies.solver.highspy_ref",
        "ies.algorithm.economic_dispatch",
        "ies.evaluator.finance",
        "ies.evaluator.sample_carbon",
        "ies.evaluator.carbon",
        "ies.evaluator.reliability",
        "ies.evaluator.financial_sensitivity",
    }
    by_id = {entry["id"]: entry for entry in idx1["artifacts"]}
    assert "ies.evaluator.carbon_reliability" not in by_id
    from pies_market.official_suite import OFFICIAL_DEVICE_MODEL_IDS

    expected_official_ids.update(OFFICIAL_DEVICE_MODEL_IDS)
    assert set(by_id) == expected_official_ids
    assert by_id["ies.generator.milp"]["consumes"] == ["ies.stage-input@1.0.0"]
    assert by_id["ies.generator.milp"]["produces"] == ["ies.solver-bundle.mps@1.0.0"]
    assert by_id["ies.generator.milp"]["math_model"] == {
        "problem_type": "milp",
        "required_capabilities": [
            "linear_objective",
            "linear_constraints",
            "integer_vars",
            "binary_vars",
        ],
        "conditional_capabilities": ["sos1"],
    }
    assert by_id["ies.evaluator.sample_carbon"]["consumes"] == ["ies.engineering-solution@1.0.0"]
    assert by_id["ies.evaluator.sample_carbon"]["produces"] == ["ies.evaluation-report@1.0.0"]
    assert by_id["ies.data_generator.monthly_tou"]["consumes"] == ["ies.data-generator-input@1.0.0"]
    assert by_id["ies.data_generator.monthly_tou"]["produces"] == ["ies.device-data@1.0.0"]
    assert by_id["ies.data_generator.seasonal_joint"]["consumes"] == ["ies.data-generator-input@1.0.0"]
    assert by_id["ies.data_generator.seasonal_joint"]["produces"] == ["ies.device-data@1.0.0"]
    assert by_id["ies.solver.highs"]["version"] == "1.16.3"
    assert by_id["ies.solver.highs"]["math_model"] == {
        "supported_problem_types": ["lp", "milp"],
        "supported_capabilities": [
            "linear_objective",
            "linear_constraints",
            "integer_vars",
            "binary_vars",
            "sos1",
        ],
    }
    assert by_id["ies.solver.highspy_ref"]["version"] == "1.2.0"
    assert by_id["ies.solver.highspy_ref"]["consumes"] == ["ies.solver-bundle.mps@1.0.0"]
    assert by_id["ies.solver.highspy_ref"]["produces"] == ["ies.primal-solution@1.0.0"]
    assert by_id["ies.solver.highspy_ref"]["math_model"] == {
        "supported_problem_types": ["lp", "milp"],
        "supported_capabilities": [
            "linear_objective",
            "linear_constraints",
            "integer_vars",
            "binary_vars",
        ],
    }
    assert by_id["ies.algorithm.economic_dispatch"]["consumes"] == ["ies.stage-input@1.0.0"]
    assert by_id["ies.algorithm.economic_dispatch"]["produces"] == ["ies.engineering-solution@1.0.0"]
    for eval_id in (
        "ies.evaluator.carbon",
        "ies.evaluator.reliability",
        "ies.evaluator.financial_sensitivity",
    ):
        assert by_id[eval_id]["consumes"] == ["ies.engineering-solution@1.0.0"]
        assert by_id[eval_id]["produces"] == ["ies.evaluation-report@1.0.0"]

    for entry in idx1["artifacts"]:
        constraint = entry["compatibility"]["pies"]
        check_version_constraint(CURRENT_PIES_VERSION, constraint, target_name="pies")
        assert constraint.endswith(",<3.0.0"), entry["id"]
        if entry["kind"] != "device_model":
            manifest = MARKET_ROOT / "artifacts/ies" / entry["id"] / entry["version"] / "plugin/plugin.yaml"
            assert load_plugin_manifest(manifest)["compatibility"]["pies"] == constraint
        pkg_file = dist1 / entry["url"]
        assert pkg_file.is_file()
        assert verify_external_sha256(pkg_file, entry["sha256"], required=True) == entry["sha256"]
        assert pkg_file.stat().st_size == entry["size_bytes"]
        if entry["kind"] == "device_model":
            assert entry["url"].endswith(".device.zip")
            assert entry["device_summary"]["category"]
            assert entry["device_summary"]["tier"] == "generic"
        if "readme_url" in entry:
            assert (dist1 / entry["readme_url"]).is_file()

    # Delisted artifact must be excluded and stale children in out_dir cleaned safely
    delisted_market = _copy_market(tmp_path / "delisted_market")
    dev_meta = delisted_market / "artifacts/ies/ies.device.solar_pv_sample/r4/meta.yaml"
    dev_meta.write_text(
        dev_meta.read_text(encoding="utf-8").replace("delisted: false", "delisted: true"),
        encoding="utf-8",
    )
    assert check_market_pr(delisted_market)["delisted_artifacts"] == 40
    dist_delisted = tmp_path / "dist_delisted"
    (dist_delisted / "stale_dir").mkdir(parents=True)
    (dist_delisted / "stale_dir" / "old.txt").write_text("stale", encoding="utf-8")
    (dist_delisted / "stale_file.txt").write_text("stale", encoding="utf-8")
    delisted_idx = build_market_index(delisted_market, dist_delisted, generated_at=ts)
    assert not (dist_delisted / "stale_dir").exists()
    assert not (dist_delisted / "stale_file.txt").exists()
    assert sorted({a["id"] for a in delisted_idx["artifacts"]}) == sorted(
        expected_official_ids - {"ies.device.solar_pv_sample"}
    )
    assert not (dist_delisted / "artifacts/ies.device.solar_pv_sample-r4.device.zip").exists()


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
    assert json.loads(chk.stdout)["artifacts_checked"] == 82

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
    assert json.loads(bld.stdout)["artifact_count"] == 43
    assert (out_dir / "index.json").is_file()


@pytest.mark.skipif(
    os.environ.get("PIES_RUN_DOCKER_TESTS") != "1",
    reason="Real Docker --network=none self-test requires PIES_RUN_DOCKER_TESTS=1",
)
def test_real_docker_network_none_selftest(tmp_path: Path) -> None:
    summary = check_market_pr(MARKET_ROOT, docker_selftest=True)
    assert summary["ok"] is True
    assert summary["docker_tests_run"] == 18

    # Real Docker timeout cleanup: sleeping plugin with timeout_seconds=1 is forcibly removed
    slow_mkt = _copy_market(tmp_path / "slow_mkt")
    plugin_dir = slow_mkt / "artifacts/ies/ies.evaluator.sample_carbon/1.3.0/plugin"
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
    # 1) Never place fixtures under 'data/' inside plugin artifacts;
    #    device_model r3 packages may bundle device_id-free seed CSVs under r3/data/
    data_dirs = [p for p in (MARKET_ROOT / "artifacts").rglob("data") if p.is_dir()]
    assert [p for p in data_dirs if "plugin" in p.parts] == []
    for data_dir in data_dirs:
        for csv_file in data_dir.rglob("*.csv"):
            assert "# device_id:" not in csv_file.read_text(encoding="utf-8")

    # 2) economic_dispatch rejects raw frozen_series_inputs and detects roles from inline interfaces
    # independently of source_prototype
    algo_manifest = MARKET_ROOT / "artifacts/ies/ies.algorithm.economic_dispatch/1.1.1/plugin/plugin.yaml"
    bad_in = tmp_path / "algo_bad_in"
    bad_in.mkdir()
    (bad_in / "request.json").write_text(json.dumps({"parameters": {}}), encoding="utf-8")
    bad_proc = _run_plugin_cli(algo_manifest, bad_in, tmp_path / "algo_bad_out")
    assert bad_proc.returncode != 0
    assert "artifact.canonical_text" in bad_proc.stderr

    base_devices = {
        "my_chp": {
            "source_prototype": {"id": "ies.device.chp"},
            "asset_origin": "new",
            "properties": {"rated_electric_kw": {"value": 500, "unit": "kW"}},
            "interfaces": {
                "electric_out": {"type": "out", "carrier": "electricity", "unit": "kW"},
                "gas_in": {"type": "in", "carrier": "gas", "unit": "m3/h"},
            },
            "predefined_interfaces": {},
        },
        "my_grid": {
            "source_prototype": {"id": "ies.device.grid_connection"},
            "asset_origin": "existing",
            "properties": {"max_import_power_kw": {"value": 1000, "unit": "kW"}},
            "interfaces": {
                "electricity_import": {"type": "out", "carrier": "electricity", "unit": "kW"},
            },
            "predefined_interfaces": {},
        },
        "my_load": {
            "source_prototype": {"id": "ies.device.electric_load"},
            "asset_origin": "existing",
            "properties": {"peak_power_kw": {"value": 500, "unit": "kW"}},
            "interfaces": {
                "electricity_demand": {"type": "predefined", "carrier": "electricity", "unit": "kW"},
                "electricity_in": {"type": "in", "carrier": "electricity", "unit": "kW"},
            },
            "predefined_interfaces": {"electricity_demand": {"mode": "constant", "value": 200}},
        },
    }
    raw_frozen_in = tmp_path / "algo_raw_frozen_in"
    raw_frozen_in.mkdir()
    (raw_frozen_in / "request.json").write_text(
        json.dumps(
            {
                "artifact": {
                    "canonical_text": json.dumps(
                        {
                            "schema": "ies.assembly",
                            "schema_version": "1.0.0",
                            "assembly": {"id": "raw_frozen_test"},
                            "project_baseline": {"resolution": "1h", "start_year": 2026},
                            "devices": base_devices,
                        }
                    ),
                    "receipt": {},
                },
                "frozen_series_inputs": {"fixed_resources": {}},
            }
        ),
        encoding="utf-8",
    )
    raw_proc = _run_plugin_cli(algo_manifest, raw_frozen_in, tmp_path / "algo_raw_frozen_out")
    assert raw_proc.returncode != 0
    assert "frozen_series_inputs" in raw_proc.stderr

    def _run_dispatch_case(
        devices_map: dict,
        tag: str,
        *,
        load_values: list[float] | None = None,
        unit_conversions: dict | None = None,
        planning_override: dict | None = None,
        expect_fail: bool = False,
    ) -> dict | subprocess.CompletedProcess[str]:
        case_in = tmp_path / f"algo_{tag}_in"
        case_out = tmp_path / f"algo_{tag}_out"
        case_in.mkdir()
        assembly_doc = {
            "schema": "ies.assembly",
            "schema_version": "1.0.0",
            "assembly": {"id": f"dispatch_{tag}"},
            "project_baseline": {"resolution": "1h", "start_year": 2026},
            "devices": devices_map,
            "planning": planning_override
            if planning_override is not None
            else {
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
        req_payload: dict[str, object] = {
            "artifact": {"canonical_text": json.dumps(assembly_doc), "receipt": {}},
            "evaluation": {"operation_years": 1},
            "series_manifest": {
                "devices": [
                    {
                        "device": "my_load",
                        "interface": "electricity_demand",
                        "values": load_values or ([100.0, 200.0, 300.0] * 2920),
                    }
                ]
            },
            "parameters": {"max_iterations": 8, "tolerance": 0.01},
        }
        if unit_conversions is not None:
            req_payload["unit_conversions"] = unit_conversions
        (case_in / "request.json").write_text(json.dumps(req_payload), encoding="utf-8")
        proc = _run_plugin_cli(algo_manifest, case_in, case_out)
        if expect_fail:
            return proc
        assert proc.returncode == 0, proc.stderr
        return json.loads((case_out / "solution.json").read_text(encoding="utf-8"))

    sol = _run_dispatch_case(base_devices, "official")
    assert "my_chp__electric_out" in sol["series"]
    assert "my_grid__electricity_import" in sol["series"]
    assert "my_load__electricity_in" in sol["series"]
    assert len(sol["series"]["my_load__electricity_in"]["values"]) == 8760
    assert sol["construction_units"][0]["instance_id"] == "my_chp"

    # Replacing load provenance ID and removing generator provenance must yield identical output
    alt_devices = json.loads(json.dumps(base_devices))
    alt_devices["my_load"]["source_prototype"] = {"id": "user.demo.device.custom_load"}
    alt_devices["my_chp"].pop("source_prototype", None)
    alt_devices["my_grid"].pop("source_prototype", None)
    sol_alt = _run_dispatch_case(alt_devices, "custom_no_proto")
    assert sol_alt == sol

    # Non-kW power port (MW) with request.unit_conversions matches 1000x kW numerically & keeps MW unit
    mw_devices = json.loads(json.dumps(base_devices))
    mw_devices["my_load"]["interfaces"]["electricity_demand"]["unit"] = "MW"
    mw_devices["my_load"]["interfaces"]["electricity_in"]["unit"] = "MW"
    power_dims = {"mass": 1, "length": 2, "time": -3}
    energy_dims = {"mass": 1, "length": 2, "time": -2}
    uc_map = {
        "W": {"to_si": 1.0, "offset": 0.0, "is_affine": False, "dims": power_dims},
        "kW": {"to_si": 1000.0, "offset": 0.0, "is_affine": False, "dims": power_dims},
        "MW": {"to_si": 1000000.0, "offset": 0.0, "is_affine": False, "dims": power_dims},
        "kWh": {"to_si": 3600000.0, "offset": 0.0, "is_affine": False, "dims": energy_dims},
    }
    sol_mw = _run_dispatch_case(
        mw_devices,
        "mw_equiv",
        load_values=[0.1, 0.2, 0.3] * 2920,
        unit_conversions=uc_map,
    )
    assert sol_mw["solver_summary"] == sol["solver_summary"]
    assert sol_mw["metrics"] == sol["metrics"]
    assert sol_mw["system_series"] == sol["system_series"]
    assert sol_mw["series"]["my_chp__electric_out"] == sol["series"]["my_chp__electric_out"]
    assert sol_mw["series"]["my_grid__electricity_import"] == sol["series"]["my_grid__electricity_import"]
    assert sol_mw["series"]["my_load__electricity_in"]["unit"] == "MW"
    assert sol_mw["series"]["my_load__electricity_in"]["values"] == [0.1, 0.2, 0.3] * 2920

    # Non-kW without unit_conversions and non-power unit (kWh) even with unit_conversions must fail clearly
    no_uc_proc = _run_dispatch_case(
        mw_devices, "mw_no_uc", load_values=[0.1, 0.2, 0.3] * 2920, expect_fail=True
    )
    assert isinstance(no_uc_proc, subprocess.CompletedProcess)
    assert no_uc_proc.returncode != 0
    assert "Unsupported electricity port unit 'MW'" in no_uc_proc.stderr

    kwh_devices = json.loads(json.dumps(base_devices))
    kwh_devices["my_load"]["interfaces"]["electricity_in"]["unit"] = "kWh"
    bad_dim_proc = _run_dispatch_case(
        kwh_devices, "bad_dim_kwh", unit_conversions=uc_map, expect_fail=True
    )
    assert isinstance(bad_dim_proc, subprocess.CompletedProcess)
    assert bad_dim_proc.returncode != 0
    assert "Unsupported electricity port unit 'kWh'" in bad_dim_proc.stderr

    # Pure-MW project (only W and MW in unit_conversions, no kW) inherits bound property unit when omitted
    pure_mw_devices = json.loads(json.dumps(mw_devices))
    pure_mw_devices["my_chp"]["properties"]["rated_electric_kw"] = {"value": 0.5, "unit": "MW"}
    pure_mw_devices["my_chp"]["interfaces"]["electric_out"]["unit"] = "MW"
    pure_mw_devices["my_grid"]["properties"]["max_import_power_kw"] = {"value": 1.0, "unit": "MW"}
    pure_mw_devices["my_grid"]["interfaces"]["electricity_import"]["unit"] = "MW"
    mw_only_uc = {
        "W": {"to_si": 1.0, "offset": 0.0, "is_affine": False, "dims": power_dims},
        "MW": {"to_si": 1000000.0, "offset": 0.0, "is_affine": False, "dims": power_dims},
    }
    plan_explicit_mw = {
        "variables": {
            "chp_cap": {
                "device_ref": "my_chp",
                "parameter": "rated_electric_kw",
                "lower_bound": "0",
                "upper_bound": "0.5",
                "unit": "MW",
            },
            "grid_limit": {
                "device_ref": "my_grid",
                "parameter": "max_import_power_kw",
                "lower_bound": "0",
                "upper_bound": "1.0",
                "unit": "MW",
            },
        },
        "construction_units": {
            "u_chp": {
                "device_ref": "my_chp",
                "mode": "optional",
                "scales": {"chp_cap": {"active_lower_bound": "0", "active_upper_bound": "0.5"}},
            }
        },
    }
    plan_omitted_mw = {
        "variables": {
            "chp_cap": {
                "device_ref": "my_chp",
                "parameter": "rated_electric_kw",
                "lower_bound": "0",
                "upper_bound": "0.5",
            },
            "grid_limit": {
                "device_ref": "my_grid",
                "parameter": "max_import_power_kw",
                "lower_bound": "0",
                "upper_bound": "1.0",
                "unit": None,
            },
        },
        "construction_units": {
            "u_chp": {
                "device_ref": "my_chp",
                "mode": "optional",
                "scales": {"chp_cap": {"active_lower_bound": "0", "active_upper_bound": "0.5"}},
            }
        },
    }
    sol_explicit_mw = _run_dispatch_case(
        pure_mw_devices,
        "pure_mw_explicit",
        load_values=[0.1, 0.2, 0.3] * 2920,
        unit_conversions=mw_only_uc,
        planning_override=plan_explicit_mw,
    )
    sol_omitted_mw = _run_dispatch_case(
        pure_mw_devices,
        "pure_mw_omitted",
        load_values=[0.1, 0.2, 0.3] * 2920,
        unit_conversions=mw_only_uc,
        planning_override=plan_omitted_mw,
    )
    assert sol_omitted_mw == sol_explicit_mw
    assert sol_omitted_mw["construction_units"][0]["scales"][0]["unit"] == "MW"
    assert sol_omitted_mw["planning_variables"][0]["unit"] == "MW"
    assert sol_omitted_mw["construction_units"][0]["scales"][0]["value"] == round(
        sol["construction_units"][0]["scales"][0]["value"] / 1000.0, 6
    )

    # 3) Neither evaluator infers renewable sources or loads from instance name substrings.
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
    carbon_manifest = MARKET_ROOT / "artifacts/ies/ies.evaluator.carbon/1.0.0/plugin/plugin.yaml"
    carbon_out = tmp_path / "eval_carbon_unbound_out"
    carbon_proc = _run_plugin_cli(carbon_manifest, eval_in, carbon_out)
    assert carbon_proc.returncode == 0, carbon_proc.stderr
    carbon_rep = json.loads((carbon_out / "evaluation_report.json").read_text(encoding="utf-8"))
    carbon_metrics = {m["id"]: m["value"] for m in carbon_rep["metrics"]}
    # Nonzero supply with no exports gives positive net campus consumption even without a bound load.
    assert carbon_metrics["total_demand_kwh"] == 0.0
    assert carbon_metrics["green_demand_share_pct"] == 0.0
    assert carbon_metrics["green_self_consumption_rate_pct"] is None
    assert carbon_metrics["renewable_supply_share_pct"] == 0.0

    rel_manifest = MARKET_ROOT / "artifacts/ies/ies.evaluator.reliability/1.0.0/plugin/plugin.yaml"
    rel_out = tmp_path / "eval_rel_unbound_out"
    rel_proc = _run_plugin_cli(rel_manifest, eval_in, rel_out)
    assert rel_proc.returncode == 0, rel_proc.stderr
    rel_rep = json.loads((rel_out / "evaluation_report.json").read_text(encoding="utf-8"))
    rel_metrics = {m["id"]: m["value"] for m in rel_rep["metrics"]}
    assert rel_metrics["worst_continuous_backup_hours"] is None
    assert rel_metrics["worst_window_eue_kwh"] is None
    assert rel_metrics["compliant_window_share_pct"] is None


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
            expected_rev = 5 if item["id"] in {"ies.device.battery", "ies.device.transport_pipe"} else 4
            assert item["revision"] == expected_rev
            assert pkg.name.endswith(".device.zip")
            with zipfile.ZipFile(pkg) as zf:
                assert not any(name.startswith("data/") for name in zf.namelist())
                model = load_safe_yaml(
                    zf.read(f"{item['id']}.device.yaml").decode("utf-8"),
                )
            for entry in (*model["properties"].values(), *model["interfaces"].values()):
                semantics = entry["engineering_semantics"]
                assert set(semantics["description"]) == {"zh-CN", "en-US"}

    # 2) One-way export produces a standalone market repo with no official_inject.yaml
    #    and preserves existing community publisher directories untouched
    target_repo = tmp_path / "standalone_market"
    summary = export_official_artifacts(MARKET_ROOT, target_repo, verify=True, docker_selftest=False)
    assert summary["ok"] is True
    assert summary["exported_count"] == 82
    assert list((target_repo / "artifacts" / "ies").rglob("official_inject.yaml")) == []
    assert (
        target_repo / "artifacts/ies/ies.generator.milp/1.0.0/plugin/_ies_shared/finance_rules.py"
    ).is_file()
    assert (
        target_repo / "artifacts/ies/ies.generator.highs_milp/1.3.1/plugin/_ies_shared/finance_rules.py"
    ).is_file()
    assert (
        target_repo / "artifacts/ies/ies.evaluator.finance/1.2.0/plugin/_ies_shared/finance_rules.py"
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
    bad_mkt = _copy_market(tmp_path / "bad_inject_mkt")
    (bad_mkt / "publishers.yaml").write_text(
        (
            'schema: ies.publishers\nschema_version: "1.0.0"\n'
            'publishers:\n  acme:\n    email: "vendor@acme.org"\n    status: active\n'
        ),
        encoding="utf-8",
    )
    src_eval = bad_mkt / "artifacts/ies/ies.evaluator.sample_carbon/1.3.0"
    acme_art = bad_mkt / "artifacts/acme/acme.evaluator.evil/1.3.0"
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
        "compatibility:\n  pies: '>=1.3.0,<3.0.0'\n"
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


def test_incremental_base_ref_decouples_suspended_publisher_and_delisted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PR check with --base-ref blocks new/edited artifacts by suspended publishers,
    while allowing admin PRs that only edit publishers.yaml or set delisted: true."""
    repo = _copy_market(tmp_path / "git_market")
    seed_dev_dir = MARKET_ROOT / "artifacts" / "ies" / "ies.device.solar_pv_sample" / "r4"
    seed_meta_text = (seed_dev_dir / "meta.yaml").read_text(encoding="utf-8").replace(
        "revision: 4", "revision: 1"
    )
    seed_yaml_text = (seed_dev_dir / "ies.device.solar_pv_sample.device.yaml").read_text(encoding="utf-8")

    (repo / "publishers.yaml").write_text(
        'schema: ies.publishers\nschema_version: "1.0.0"\n'
        'publishers:\n  acme:\n    email: "vendor@acme.org"\n    status: suspended\n',
        encoding="utf-8",
    )
    acme_r1 = repo / "artifacts" / "acme" / "acme.device.pump" / "r1"
    acme_r1.mkdir(parents=True)
    r1_meta_active = seed_meta_text.replace("ies.device.solar_pv_sample", "acme.device.pump").replace(
        "publisher: ies", "publisher: acme"
    )
    (acme_r1 / "meta.yaml").write_text(r1_meta_active, encoding="utf-8")
    (acme_r1 / "acme.device.pump.device.yaml").write_text(
        seed_yaml_text.replace("ies.device.solar_pv_sample", "acme.device.pump"),
        encoding="utf-8",
    )
    (acme_r1 / "README.md").write_text("# ACME Pump r1\n", encoding="utf-8")

    diff_state: dict[str, bytes] = {"stdout": b""}
    show_state: dict[str, str] = {}

    def fake_git_run(cmd: list[str], **kwargs: object) -> SimpleNamespace:
        del kwargs
        if "diff" in cmd:
            return SimpleNamespace(returncode=0, stdout=diff_state["stdout"], stderr=b"")
        if "ls-tree" in cmd:
            rel = cmd[-1]
            exists = any(k.startswith(f"main:{rel}/") or k == f"main:{rel}" for k in show_state)
            return SimpleNamespace(returncode=0, stdout=f"{rel}\n" if exists else "", stderr="")
        if "show" in cmd:
            spec = cmd[-1]
            if spec in show_state:
                return SimpleNamespace(returncode=0, stdout=show_state[spec], stderr="")
            return SimpleNamespace(returncode=128, stdout="", stderr="not found")
        raise AssertionError(f"Unexpected command: {cmd}")

    monkeypatch.setattr(subprocess, "run", fake_git_run)

    # 1) Admin PR only suspending acme in publishers.yaml -> PASSES
    diff_state["stdout"] = b"M\x00publishers.yaml\x00"
    assert check_market_pr(repo, base_ref="main")["ok"] is True

    # 2) Admin PR delisting acme's historical r1 artifact -> PASSES
    rel_r1_meta = "artifacts/acme/acme.device.pump/r1/meta.yaml"
    show_state[f"main:{rel_r1_meta}"] = r1_meta_active
    (acme_r1 / "meta.yaml").write_text(
        r1_meta_active.replace("delisted: false", "delisted: true"), encoding="utf-8"
    )
    diff_state["stdout"] = f"M\x00{rel_r1_meta}\x00".encode()
    assert check_market_pr(repo, base_ref="main")["delisted_artifacts"] == 40

    # 3) Modifying published r1 -> REJECTED (immutable); adding r2 while suspended -> REJECTED
    (acme_r1 / "meta.yaml").write_text(r1_meta_active, encoding="utf-8")
    diff_state["stdout"] = b"M\x00artifacts/acme/acme.device.pump/r1/acme.device.pump.device.yaml\x00"
    with pytest.raises(MarketValidationError, match="immutable"):
        check_market_pr(repo, base_ref="main")

    acme_r2 = repo / "artifacts" / "acme" / "acme.device.pump" / "r2"
    acme_r2.mkdir(parents=True)
    (acme_r2 / "meta.yaml").write_text(
        r1_meta_active.replace("revision: 1", "revision: 2"), encoding="utf-8"
    )
    (acme_r2 / "acme.device.pump.device.yaml").write_text(
        (acme_r1 / "acme.device.pump.device.yaml").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (acme_r2 / "README.md").write_text("# ACME Pump r2\n", encoding="utf-8")
    diff_state["stdout"] = (
        b"A\x00artifacts/acme/acme.device.pump/r2/meta.yaml\x00"
        b"A\x00artifacts/acme/acme.device.pump/r2/acme.device.pump.device.yaml\x00"
    )
    with pytest.raises(MarketValidationError, match="explicit status='active'"):
        check_market_pr(repo, base_ref="main")


@pytest.mark.skipif(shutil.which("git") is None, reason="git CLI not installed in container")
def test_incremental_base_ref_real_git_repo(tmp_path: Path) -> None:
    """Real git CLI end-to-end verification of `--base-ref` diff & `git show` behavior."""
    repo = _copy_market(tmp_path / "real_git_market")
    seed_dev_dir = MARKET_ROOT / "artifacts" / "ies" / "ies.device.solar_pv_sample" / "r4"
    seed_meta_text = (seed_dev_dir / "meta.yaml").read_text(encoding="utf-8").replace(
        "revision: 4", "revision: 1"
    )
    seed_yaml_text = (seed_dev_dir / "ies.device.solar_pv_sample.device.yaml").read_text(encoding="utf-8")

    (repo / "publishers.yaml").write_text(
        'schema: ies.publishers\nschema_version: "1.0.0"\n'
        'publishers:\n  acme:\n    email: "vendor@acme.org"\n    status: active\n',
        encoding="utf-8",
    )
    acme_r1 = repo / "artifacts" / "acme" / "acme.device.pump" / "r1"
    acme_r1.mkdir(parents=True)
    (acme_r1 / "meta.yaml").write_text(
        seed_meta_text.replace("ies.device.solar_pv_sample", "acme.device.pump").replace(
            "publisher: ies", "publisher: acme"
        ),
        encoding="utf-8",
    )
    (acme_r1 / "acme.device.pump.device.yaml").write_text(
        seed_yaml_text.replace("ies.device.solar_pv_sample", "acme.device.pump"),
        encoding="utf-8",
    )
    (acme_r1 / "README.md").write_text("# ACME Pump r1\n", encoding="utf-8")

    def git(*args: str) -> None:
        proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=False)
        assert proc.returncode == 0, f"git {args} failed: {proc.stderr}"

    git("init", "-b", "main")
    git("config", "user.email", "ci@ies.local")
    git("config", "user.name", "CI")
    git("add", ".")
    git("commit", "-m", "initial")

    git("checkout", "-b", "admin-suspend", "main")
    (repo / "publishers.yaml").write_text(
        'schema: ies.publishers\nschema_version: "1.0.0"\n'
        'publishers:\n  acme:\n    email: "vendor@acme.org"\n    status: suspended\n',
        encoding="utf-8",
    )
    git("commit", "-am", "suspend acme")
    assert check_market_pr(repo, base_ref="main")["ok"] is True

    git("checkout", "main")
    git("merge", "--ff-only", "admin-suspend")

    git("checkout", "-b", "admin-delist", "main")
    meta_r1 = acme_r1 / "meta.yaml"
    meta_r1.write_text(
        meta_r1.read_text(encoding="utf-8").replace("delisted: false", "delisted: true"),
        encoding="utf-8",
    )
    git("commit", "-am", "delist acme r1")
    assert check_market_pr(repo, base_ref="main")["delisted_artifacts"] == 36

    git("checkout", "-b", "acme-new-r2", "main")
    acme_r2 = repo / "artifacts" / "acme" / "acme.device.pump" / "r2"
    acme_r2.mkdir(parents=True)
    r2_meta_text = (
        (acme_r1 / "meta.yaml")
        .read_text(encoding="utf-8")
        .replace("revision: 1", "revision: 2")
        .replace("delisted: true", "delisted: false")
    )
    (acme_r2 / "meta.yaml").write_text(r2_meta_text, encoding="utf-8")
    (acme_r2 / "acme.device.pump.device.yaml").write_text(
        (acme_r1 / "acme.device.pump.device.yaml").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (acme_r2 / "README.md").write_text("# ACME Pump r2\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "submit acme r2 while suspended")
    with pytest.raises(MarketValidationError, match="explicit status='active'"):
        check_market_pr(repo, base_ref="main")


@pytest.mark.skipif(shutil.which("git") is None, reason="git CLI not installed in container")
def test_pr_immutability_and_submission_ownership_real_git_repo(tmp_path: Path) -> None:
    """Real git verification of published-version immutability, registry diff guards,
    and pre-merge maintainer ownership re-checks against main."""
    repo = _copy_market(tmp_path / "immutability_git_market")
    seed_dev_dir = MARKET_ROOT / "artifacts" / "ies" / "ies.device.solar_pv_sample" / "r4"
    seed_meta_text = (seed_dev_dir / "meta.yaml").read_text(encoding="utf-8").replace(
        "revision: 4", "revision: 1"
    )
    seed_yaml_text = (seed_dev_dir / "ies.device.solar_pv_sample.device.yaml").read_text(
        encoding="utf-8"
    )

    def _make_sub_body(publisher: str, artifact_id: str, revision: int, email: str) -> str:
        payload = {
            "schema": "ies.market-submission",
            "schema_version": "1.0.0",
            "kind": "device_model",
            "artifact_id": artifact_id,
            "publisher": publisher,
            "revision": revision,
            "maintainer_email": email,
            "package_filename": f"{artifact_id}-r{revision}.device.zip",
            "sha256": "0" * 64,
        }
        return f"Automated submission.\n\n```json\n{json.dumps(payload, indent=2)}\n```\n"

    (repo / "publishers.yaml").write_text(
        'schema: ies.publishers\nschema_version: "1.0.0"\n'
        'publishers:\n  acme:\n    email: "old@acme.org"\n    status: active\n',
        encoding="utf-8",
    )
    acme_r1 = repo / "artifacts" / "acme" / "acme.device.pump" / "r1"
    acme_r1.mkdir(parents=True)
    r1_meta = seed_meta_text.replace("ies.device.solar_pv_sample", "acme.device.pump").replace(
        "publisher: ies", "publisher: acme"
    )
    r1_yaml = seed_yaml_text.replace("ies.device.solar_pv_sample", "acme.device.pump")
    (acme_r1 / "meta.yaml").write_text(r1_meta, encoding="utf-8")
    (acme_r1 / "acme.device.pump.device.yaml").write_text(r1_yaml, encoding="utf-8")
    (acme_r1 / "README.md").write_text("# ACME Pump r1\n", encoding="utf-8")

    def git(*args: str) -> None:
        proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=False)
        assert proc.returncode == 0, f"git {args} failed: {proc.stderr}"

    git("init", "-b", "main")
    git("config", "user.email", "ci@ies.local")
    git("config", "user.name", "CI")
    git("add", ".")
    git("commit", "-m", "initial")

    # 1) Active publisher modifying published r1 YAML -> REJECTED as immutable
    git("checkout", "-b", "edit-published-r1", "main")
    (acme_r1 / "README.md").write_text("# Mutated r1\n", encoding="utf-8")
    git("commit", "-am", "mutate published r1")
    with pytest.raises(MarketValidationError, match="immutable"):
        check_market_pr(repo, base_ref="main")

    # 2) Deleting entire published r1 directory -> REJECTED as immutable
    git("checkout", "-b", "delete-published-r1", "main")
    shutil.rmtree(acme_r1)
    git("add", "-A")
    git("commit", "-m", "delete published r1")
    with pytest.raises(MarketValidationError, match="immutable"):
        check_market_pr(repo, base_ref="main")

    # 3) Valid submission PR for new r2 by old@acme.org -> PASSES before handover
    git("checkout", "-b", "submit/acme.device.pump-r2", "main")
    acme_r2 = repo / "artifacts" / "acme" / "acme.device.pump" / "r2"
    acme_r2.mkdir(parents=True)
    (acme_r2 / "meta.yaml").write_text(r1_meta.replace("revision: 1", "revision: 2"), encoding="utf-8")
    (acme_r2 / "acme.device.pump.device.yaml").write_text(r1_yaml, encoding="utf-8")
    (acme_r2 / "README.md").write_text("# ACME Pump r2\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "submit acme r2")
    body_old = _make_sub_body("acme", "acme.device.pump", 2, "old@acme.org")
    assert (
        check_market_pr(
            repo,
            base_ref="main",
            pr_head_ref="submit/acme.device.pump-r2",
            pr_body=body_old,
        )["ok"]
        is True
    )

    # 4) Admin hands over acme email from old@acme.org -> new@acme.org on main
    git("checkout", "main")
    (repo / "publishers.yaml").write_text(
        'schema: ies.publishers\nschema_version: "1.0.0"\n'
        'publishers:\n  acme:\n    email: "new@acme.org"\n    status: active\n',
        encoding="utf-8",
    )
    git("commit", "-am", "handover acme to new@acme.org")

    # Re-checking the pending PR with stale old@acme.org metadata against updated main -> REJECTED
    git("checkout", "submit/acme.device.pump-r2")
    git("merge", "--no-edit", "main")
    with pytest.raises(MarketValidationError, match="does not match current maintainer"):
        check_market_pr(
            repo,
            base_ref="main",
            pr_head_ref="submit/acme.device.pump-r2",
            pr_body=body_old,
        )

    # Once new@acme.org resubmits and updates the PR body -> PASSES
    body_new = _make_sub_body("acme", "acme.device.pump", 2, "new@acme.org")
    assert (
        check_market_pr(
            repo,
            base_ref="main",
            pr_head_ref="submit/acme.device.pump-r2",
            pr_body=body_new,
        )["ok"]
        is True
    )

    # 5) Registered publisher submission PR trying to edit publishers.yaml -> REJECTED
    (repo / "publishers.yaml").write_text(
        'schema: ies.publishers\nschema_version: "1.0.0"\n'
        'publishers:\n  acme:\n    email: "hijack@acme.org"\n    status: active\n',
        encoding="utf-8",
    )
    git("commit", "-am", "try editing publishers.yaml")
    with pytest.raises(MarketValidationError, match="cannot modify publishers.yaml"):
        check_market_pr(
            repo,
            base_ref="main",
            pr_head_ref="submit/acme.device.pump-r2",
            pr_body=body_new,
        )

    # 6) First-time registration PR for new publisher 'beta' adding only itself -> PASSES
    git("checkout", "-b", "submit/beta.device.pump-r1", "main")
    (repo / "publishers.yaml").write_text(
        'schema: ies.publishers\nschema_version: "1.0.0"\n'
        'publishers:\n'
        '  acme:\n    email: "new@acme.org"\n    status: active\n'
        '  beta:\n    email: "owner@beta.org"\n    status: active\n',
        encoding="utf-8",
    )
    beta_r1 = repo / "artifacts" / "beta" / "beta.device.pump" / "r1"
    beta_r1.mkdir(parents=True)
    (beta_r1 / "meta.yaml").write_text(
        r1_meta.replace("acme.device.pump", "beta.device.pump").replace("publisher: acme", "publisher: beta"),
        encoding="utf-8",
    )
    (beta_r1 / "beta.device.pump.device.yaml").write_text(
        r1_yaml.replace("acme.device.pump", "beta.device.pump"), encoding="utf-8"
    )
    (beta_r1 / "README.md").write_text("# Beta Pump r1\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "register beta and submit r1")
    body_beta = _make_sub_body("beta", "beta.device.pump", 1, "owner@beta.org")
    assert (
        check_market_pr(
            repo,
            base_ref="main",
            pr_head_ref="submit/beta.device.pump-r1",
            pr_body=body_beta,
        )["ok"]
        is True
    )

    # 7) First-time registration PR modifying another publisher's email -> REJECTED
    (repo / "publishers.yaml").write_text(
        'schema: ies.publishers\nschema_version: "1.0.0"\n'
        'publishers:\n'
        '  acme:\n    email: "tampered@acme.org"\n    status: active\n'
        '  beta:\n    email: "owner@beta.org"\n    status: active\n',
        encoding="utf-8",
    )
    git("commit", "-am", "tamper acme email during beta registration")
    with pytest.raises(MarketValidationError, match="cannot modify existing publisher"):
        check_market_pr(
            repo,
            base_ref="main",
            pr_head_ref="submit/beta.device.pump-r1",
            pr_body=body_beta,
        )


def test_official_artifacts_bilingual_docs_media_and_unsafe_svg_rejection(tmp_path: Path) -> None:
    from pies_market._contracts import validate_plugin_package
    from pies_market.official_suite import build_official_suite_bundle

    dist = tmp_path / "dist_media"
    idx = build_market_index(MARKET_ROOT, dist, generated_at="2026-12-12T00:00:00Z")
    validate_market_index(idx)
    assert len(idx["artifacts"]) == 43
    for entry in idx["artifacts"]:
        assert (dist / entry["readme_url"]).is_file()
        assert (dist / entry["readme_zh_url"]).is_file()
        assert (dist / entry["changelog_url"]).is_file()
        assert (dist / entry["changelog_zh_url"]).is_file()
        media = entry["media"]
        assert len(media) == 1
        assert media[0]["media_type"] == "image/svg+xml"
        assert (dist / media[0]["url"]).is_file()

    suite_dir = tmp_path / "suite_docs"
    manifest = build_official_suite_bundle(MARKET_ROOT, suite_dir)
    assert len(manifest["artifacts"]) == 21
    for item in manifest["artifacts"]:
        docs = item["docs"]
        for key in ("readme_en", "readme_zh", "changelog_en", "changelog_zh"):
            assert (suite_dir / docs[key]).is_file()
        media = item["media"]
        assert len(media) == 1 and (suite_dir / media[0]["file"]).is_file()

    # Unsafe SVG containing <script> must be rejected during market scan and plugin packaging
    bad_market = _copy_market(tmp_path / "bad_svg_market")
    bad_svg = bad_market / "artifacts/ies/ies.device.heat_pump/r4/assets/overview.svg"
    bad_svg.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
        encoding="utf-8",
    )
    with pytest.raises(MarketError, match="forbidden active/scriptable SVG"):
        check_market_pr(bad_market)

    bad_plugin_dir = bad_market / "artifacts/ies/ies.data_generator.naive/2.0.0/plugin"
    (bad_plugin_dir / "assets/overview.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"/>', encoding="utf-8"
    )
    with pytest.raises(MarketError, match="forbidden active/scriptable SVG"):
        validate_plugin_package(bad_plugin_dir, require_market_fields=True)

    # Namespaced forbidden elements/attrs and entity-encoded javascript: must also be rejected
    for malicious_svg in (
        (
            '<svg xmlns="http://www.w3.org/2000/svg" xmlns:s="http://www.w3.org/2000/svg">'
            "<s:script>alert(1)</s:script></svg>"
        ),
        (
            '<svg xmlns="http://www.w3.org/2000/svg" xmlns:x="http://www.w3.org/2000/svg">'
            "<x:foreignObject/></svg>"
        ),
        (
            '<svg xmlns="http://www.w3.org/2000/svg" xmlns:a="http://www.w3.org/1999/xlink">'
            '<a a:href="&#106;avascript:alert(1)"><rect width="10" height="10"/></a></svg>'
        ),
    ):
        (bad_plugin_dir / "assets/overview.svg").write_text(malicious_svg, encoding="utf-8")
        with pytest.raises(MarketError, match="forbidden active/scriptable SVG"):
            validate_plugin_package(bad_plugin_dir, require_market_fields=True)





@pytest.mark.parametrize(
    ("slug", "version", "schema", "bad_row", "reason"),
    [
        ("tou_tariff", "3.0.0", "ies.device-data", "0,nan", "non-finite"),
        ("naive", "2.0.0", "ies.device-data", "1,10", "non-contiguous"),
        ("seasonal_joint", "2.0.0", "ies.device-data", "0,10", "column count"),
    ],
)
def test_generator_output_contract_rejects_bad_rows(tmp_path, slug, version, schema, bad_row, reason):
    from pies_market._contracts import validate_stage_outputs

    plugin = MARKET_ROOT / "artifacts/ies" / f"ies.data_generator.{slug}" / version / "plugin"
    lines = (plugin / "tests/minimal/expected/output.csv").read_text(encoding="utf-8").splitlines()
    first = next(i for i, row in enumerate(lines) if row.startswith("0,"))
    lines[first] = bad_row
    (tmp_path / "output.csv").write_text("\n".join(lines), encoding="utf-8")
    with pytest.raises(MarketError, match=reason):
        validate_stage_outputs("data_generator", tmp_path, produces=[f"{schema}@1.0.0"])


def test_regional_economics_validation_csv_isolation_and_market_summary(tmp_path: Path) -> None:
    import copy

    from pies_market.device_validate import build_device_summary

    base_doc = {
        "schema": "ies.device-model",
        "schema_version": "1.0.0",
        "device": {
            "id": "acme.device.multi_region_grid",
            "names": {"zh-CN": "多地区电网", "en-US": "Multi-Region Grid"},
            "category": "boundary",
            "tier": "specialized",
        },
        "asset_origin": "existing",
        "properties": {"max_kw": {"value": 1000, "unit": "kW"}},
        "interfaces": {
            "elec_in": {
                "type": "out",
                "carrier": "electricity",
                "unit": "kW",
                "valid_range": {"minimum": 0, "maximum": {"property_ref": "max_kw"}},
            }
        },
        "equations": {"variables": {}, "relations": []},
        "regional_economics": {
            "CN-Mainland": {
                "price_basis": "tax_inclusive",
                "energy_tariffs": {
                    "elec_in": {
                        "direction": "purchase",
                        "tax_category": "power_trade",
                        "pricing": {
                            "kind": "constant",
                            "value": {"value": "0.65", "unit": "CNY/kWh"},
                        },
                    }
                },
            },
            "US": {
                "price_basis": "tax_exclusive",
                "energy_tariffs": {
                    "elec_in": {
                        "direction": "purchase",
                        "tax_category": "energy_purchase_tax",
                        "pricing": {
                            "kind": "constant",
                            "value": {"value": "0.12", "unit": "USD/kWh"},
                        },
                    }
                },
            },
        },
    }
    validated = validate_device_model_mapping(base_doc)
    summary = build_device_summary(validated)
    assert summary["has_economics"] is True
    assert "economics_summary" not in summary
    assert "seed_datasets" not in summary
    assert summary["supported_regions"] == ["CN-Mainland", "US"]
    assert summary["regional_economics_summary"]["CN-Mainland"]["currency"] == "CNY"
    assert summary["regional_economics_summary"]["CN-Mainland"]["price_basis"] == "tax_inclusive"
    assert summary["regional_economics_summary"]["US"]["currency"] == "USD"
    assert summary["regional_economics_summary"]["US"]["price_basis"] == "tax_exclusive"

    # Reject retired single-block economics (standalone or alongside regional_economics)
    single_only = copy.deepcopy(base_doc)
    del single_only["regional_economics"]
    single_only["economics"] = copy.deepcopy(base_doc["regional_economics"]["CN-Mainland"])
    with pytest.raises(MarketError):
        validate_device_model_mapping(single_only)

    both = copy.deepcopy(base_doc)
    both["economics"] = {"price_basis": "tax_inclusive"}
    with pytest.raises(MarketError):
        validate_device_model_mapping(both)

    # Reject time_series / path pricing in device prototype
    ts_pricing = copy.deepcopy(base_doc)
    ts_pricing["regional_economics"]["CN-Mainland"]["energy_tariffs"]["elec_in"]["pricing"] = {
        "kind": "time_series",
        "mode": "data_full",
        "path": "data/cn_tou.price.csv",
    }
    with pytest.raises(MarketError):
        validate_device_model_mapping(ts_pricing)

    # Reject bundled data/*.csv directory in active market device artifact
    bad_csv_market = _copy_market(tmp_path / "bad_csv_market")
    data_dir = bad_csv_market / "artifacts/ies/ies.device.pv/r4/data"
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "seed.csv").write_text("step,v\n0,1.0\n", encoding="utf-8")
    with pytest.raises(MarketError, match="Unauthorized entry"):
        check_market_pr(bad_csv_market, docker_selftest=False)

    # Reject CUSTOM key, invalid region code, nested quote_region, missing price_basis
    for bad_key in ("CUSTOM", "cn-mainland", "USA", "12"):
        bad = copy.deepcopy(base_doc)
        bad["regional_economics"] = {bad_key: copy.deepcopy(base_doc["regional_economics"]["US"])}
        with pytest.raises(MarketError):
            validate_device_model_mapping(bad)

    nested_qr = copy.deepcopy(base_doc)
    nested_qr["regional_economics"]["US"]["quote_region"] = "US"
    with pytest.raises(MarketError):
        validate_device_model_mapping(nested_qr)

    missing_pb = copy.deepcopy(base_doc)
    del missing_pb["regional_economics"]["US"]["price_basis"]
    with pytest.raises(MarketError):
        validate_device_model_mapping(missing_pb)


def test_delisted_skips_tightened_schema_while_active_rejects_deprecated_fields(
    tmp_path: Path,
) -> None:
    """ADR-0024: delisted 归档仅验 meta 与源存在性，活跃产物严格拦截 advanced/tests[].input/sdk。"""
    # 1. Real market contains delisted 1.4.0 & 1.16.1 (which retain frozen advanced.streaming_bundle)
    #    and passes check_market_pr cleanly.
    res = check_market_pr(MARKET_ROOT, docker_selftest=False)
    assert res["ok"] is True
    assert res["delisted_artifacts"] == 39

    # 2. Active plugin with retired `advanced.streaming_bundle` is strictly rejected
    bad_adv = _copy_market(tmp_path / "active_adv")
    solver_yaml = bad_adv / "artifacts/ies/ies.solver.highs/1.16.3/plugin/plugin.yaml"
    solver_yaml.write_text(
        solver_yaml.read_text(encoding="utf-8") + "advanced:\n  streaming_bundle: true\n",
        encoding="utf-8",
    )
    with pytest.raises(MarketError, match="advanced"):
        check_market_pr(bad_adv, docker_selftest=False)

    # 3. Active plugin with retired single-file `tests[].input` is strictly rejected
    bad_input = _copy_market(tmp_path / "active_tests_input")
    solver_yaml2 = bad_input / "artifacts/ies/ies.solver.highs/1.16.3/plugin/plugin.yaml"
    solver_yaml2.write_text(
        solver_yaml2.read_text(encoding="utf-8").replace(
            "in: tests/minimal_mps/in", "input: tests/minimal_mps/in"
        ),
        encoding="utf-8",
    )
    with pytest.raises(MarketError):
        check_market_pr(bad_input, docker_selftest=False)

    # 4. Active artifact with retired `compatibility.sdk` in meta.yaml is strictly rejected
    bad_sdk = _copy_market(tmp_path / "active_compat_sdk")
    solver_meta = bad_sdk / "artifacts/ies/ies.solver.highs/1.16.3/meta.yaml"
    solver_meta.write_text(
        solver_meta.read_text(encoding="utf-8").replace(
            "  pies: '>=2.2.0,<3.0.0'\n",
            "  pies: '>=2.2.0,<3.0.0'\n  sdk: '>=1.0.0'\n",
        ),
        encoding="utf-8",
    )
    with pytest.raises(MarketError, match="sdk"):
        check_market_pr(bad_sdk, docker_selftest=False)


def test_migration_entrypoint_rejects_illegal_paths_and_flags(tmp_path: Path) -> None:
    """Market validator rejects missing, absolute, traversal, inline-flag, and invalid migration specs."""
    from pies_market._contracts import validate_plugin_package

    src = MARKET_ROOT / "artifacts/ies/ies.data_generator.naive/2.0.0/plugin"
    valid_dir = tmp_path / "valid_mig"
    shutil.copytree(src, valid_dir)
    valid_res = validate_plugin_package(valid_dir, require_market_fields=True)
    assert valid_res["plugin_id"] == "ies.data_generator.naive"

    bad_entrypoints: list[list[str]] = [
        ["python3", "missing_migrate.py"],
        ["python3", "/etc/passwd"],
        ["/usr/bin/python3", "migrate.py"],
        ["python3", "../migrate.py"],
        ["python3", "./../migrate.py"],
        ["python3", "sub\\migrate.py"],
        ["python3", "-c", "print(1)"],
        ["python3", "-m", "migrate"],
        ["python3"],
    ]
    base_yaml = (src / "plugin.yaml").read_text(encoding="utf-8")
    for idx, bad_cmd in enumerate(bad_entrypoints):
        case_dir = tmp_path / f"bad_mig_{idx}"
        shutil.copytree(src, case_dir)
        manifest = load_safe_yaml(base_yaml)
        manifest["migration"]["entrypoint"] = bad_cmd
        (case_dir / "plugin.yaml").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        with pytest.raises(MarketError):
            validate_plugin_package(case_dir, require_market_fields=True)

    # Invalid migration.from_versions syntax is also rejected
    bad_ver_dir = tmp_path / "bad_mig_ver"
    shutil.copytree(src, bad_ver_dir)
    manifest = load_safe_yaml(base_yaml)
    manifest["migration"]["from_versions"] = "not-a-semver"
    (bad_ver_dir / "plugin.yaml").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(MarketError):
        validate_plugin_package(bad_ver_dir, require_market_fields=True)


def _run_plugin_script(script: Path, work_in: Path, work_out: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(script)],
        env={**os.environ, "PIES_WORK_IN": str(work_in), "PIES_WORK_OUT": str(work_out)},
        capture_output=True,
        text=True,
        check=False,
    )


def test_naive_v2_periodic_growth_and_migration(tmp_path: Path) -> None:
    """`naive@2.0.0` supports day/week/year growth, rejects non-multiples, and migrates 1.x."""
    from pies_market._contracts import validate_stage_outputs

    plugin_dir = MARKET_ROOT / "artifacts/ies/ies.data_generator.naive/2.0.0/plugin"
    gen_script = plugin_dir / "generate.py"
    mig_script = plugin_dir / "migrate.py"

    def _run_naive(
        case: str,
        *,
        src_vals: list[float],
        horizon: int,
        start_year: int,
        params: dict[str, object],
    ) -> tuple[subprocess.CompletedProcess[str], Path]:
        w_in = tmp_path / f"{case}_in"
        w_out = tmp_path / f"{case}_out"
        (w_in / "inputs").mkdir(parents=True)
        src_lines = [
            "# schema: ies.device-data",
            "# schema_version: 1.0.0",
            "# dataset_id: src_1",
            "# source_mode: data_raw",
            "# resolution: 1h",
            "# unit.load: kW",
            "step,load",
            *[f"{i},{v}" for i, v in enumerate(src_vals)],
        ]
        (w_in / "inputs" / "ref_0.csv").write_text("\n".join(src_lines) + "\n", encoding="utf-8")
        (w_in / "context.json").write_text(
            json.dumps(
                {
                    "schema": "ies.data-generator-input",
                    "schema_version": "1.0.0",
                    "target_dataset_id": 10,
                    "output_csv_dataset_id": "dataset_10",
                    "project_baseline": {
                        "resolution": "1h",
                        "start_year": start_year,
                        "operation_years": max(1, horizon // 8760),
                        "scenario_mode": "single",
                        "step_duration_hours": 1.0,
                        "horizon_point_count": horizon,
                    },
                    "expected_output": {
                        "schema": "ies.device-data",
                        "resolution": "1h",
                        "source_mode": "data_full",
                        "columns": [{"name": "load", "unit": "kW"}],
                    },
                    "resolved_references": [
                        {
                            "slot": "ref_0",
                            "param_path": "source",
                            "dataset_id": 1,
                            "column": "load",
                            "resolution": "1h",
                            "input_path": "/work/in/inputs/ref_0.csv",
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        (w_in / "parameters.json").write_text(json.dumps(params), encoding="utf-8")
        return _run_plugin_script(gen_script, w_in, w_out), w_out

    def _read_vals(out_dir: Path) -> list[float]:
        rows = [
            ln.split(",")[1]
            for ln in (out_dir / "output.csv").read_text(encoding="utf-8").splitlines()
            if ln and not ln.startswith("#") and not ln.startswith("step,")
        ]
        return [float(x) for x in rows]

    # 1. Daily growth (24h source over 48h, scale=2.0, multiplier=1.1)
    proc, out_day = _run_naive(
        "day",
        src_vals=[10.0 + i for i in range(24)],
        horizon=48,
        start_year=2025,
        params={
            "source": {"dataset_id": 1, "column": "load"},
            "scale": 2.0,
            "enable_periodic_growth": True,
            "growth_period": "day",
            "period_multiplier": 1.1,
        },
    )
    assert proc.returncode == 0, proc.stderr
    validate_stage_outputs("data_generator", out_day, produces=["ies.device-data@1.0.0"])
    day_vals = _read_vals(out_day)
    assert day_vals[0] == pytest.approx(20.0)
    assert day_vals[24] == pytest.approx(22.0)

    # 2. Weekly growth (24h source over 14d = 336h, multiplier=1.05)
    proc, out_week = _run_naive(
        "week",
        src_vals=[100.0] * 24,
        horizon=336,
        start_year=2025,
        params={
            "source": {"dataset_id": 1, "column": "load"},
            "scale": 1.0,
            "enable_periodic_growth": True,
            "growth_period": "week",
            "period_multiplier": 1.05,
        },
    )
    assert proc.returncode == 0, proc.stderr
    week_vals = _read_vals(out_week)
    assert week_vals[167] == pytest.approx(100.0)
    assert week_vals[168] == pytest.approx(105.0)

    # 3. Yearly growth across leap year 2024 (366d=8784h) -> 2025 (365d=8760h)
    proc, out_year = _run_naive(
        "year_leap",
        src_vals=[50.0] * 24,
        horizon=8784 + 8760,
        start_year=2024,
        params={
            "source": {"dataset_id": 1, "column": "load"},
            "scale": 1.0,
            "enable_periodic_growth": True,
            "growth_period": "year",
            "period_multiplier": 1.1,
        },
    )
    assert proc.returncode == 0, proc.stderr
    year_vals = _read_vals(out_year)
    assert year_vals[8760] == pytest.approx(50.0)   # 2024-12-31 00:00 still year 0
    assert year_vals[8784] == pytest.approx(55.0)   # 2025-01-01 00:00 enters year 1

    # 4. Non-multiple period fails when enabled, passes when disabled
    proc_bad, _ = _run_naive(
        "non_multiple",
        src_vals=[10.0] * 5,
        horizon=24,
        start_year=2025,
        params={
            "source": {"dataset_id": 1, "column": "load"},
            "enable_periodic_growth": True,
            "growth_period": "day",
            "period_multiplier": 1.1,
        },
    )
    assert proc_bad.returncode != 0
    assert "integer multiple" in proc_bad.stderr

    proc_disabled, _ = _run_naive(
        "disabled_bypass",
        src_vals=[10.0] * 5,
        horizon=24,
        start_year=2025,
        params={
            "source": {"dataset_id": 1, "column": "load"},
            "enable_periodic_growth": False,
            "growth_period": "day",
            "period_multiplier": 1.1,
        },
    )
    assert proc_disabled.returncode == 0, proc_disabled.stderr

    # 5. 1.x migration: carry_last retired, non-zero & zero annual_growth_rate mapped cleanly
    src_ref = {"dataset_id": 1, "column": "load"}
    for tag, legacy, expected in (
        (
            "growth",
            {"source": src_ref, "method": "carry_last", "scale": 1.2, "annual_growth_rate": 0.05},
            {
                "source": src_ref,
                "scale": 1.2,
                "enable_periodic_growth": True,
                "growth_period": "year",
                "period_multiplier": 1.05,
            },
        ),
        (
            "zero",
            {
                "source": src_ref,
                "method": "repeat_cycle",
                "output_mode": "data_repeat",
                "repeat_span": "day",
                "annual_growth_rate": 0.0,
            },
            {
                "source": src_ref,
                "enable_periodic_growth": False,
                "growth_period": "year",
                "period_multiplier": 1.0,
            },
        ),
    ):
        m_in = tmp_path / f"mig_{tag}_in"
        m_out = tmp_path / f"mig_{tag}_out"
        m_in.mkdir()
        (m_in / "migration_request.json").write_text(
            json.dumps({"from_version": "1.0.0", "to_version": "2.0.0", "parameters": legacy}),
            encoding="utf-8",
        )
        m_proc = _run_plugin_script(mig_script, m_in, m_out)
        assert m_proc.returncode == 0, m_proc.stderr
        actual = json.loads((m_out / "migration_result.json").read_text(encoding="utf-8"))
        assert actual == {"parameters": expected}


def test_tou_tariff_v3_custom_30min_negative_price_and_migration(tmp_path: Path) -> None:
    """`tou_tariff@3.0.0` supports 30min wrap-around & negative prices, rejects 1h :30, migrates <3.0.0."""
    from pies_market._contracts import validate_stage_outputs

    plugin_dir = MARKET_ROOT / "artifacts/ies/ies.data_generator.tou_tariff/3.0.0/plugin"
    gen_script = plugin_dir / "generate.py"
    mig_script = plugin_dir / "migrate.py"

    custom_periods = [
        {"label": "深谷", "start": "23:30", "end": "06:30", "price": 0.25},
        {"label": "平段", "start": "06:30", "end": "11:30", "price": 0.60},
        {"label": "负电价", "start": "11:30", "end": "14:30", "price": -0.15},
        {"label": "尖峰", "start": "14:30", "end": "23:30", "price": 1.30},
    ]

    def _run_tou(
        case: str,
        *,
        resolution: str,
        step_hours: float,
        horizon: int,
        params: dict[str, object],
    ) -> tuple[subprocess.CompletedProcess[str], Path]:
        w_in = tmp_path / f"tou_{case}_in"
        w_out = tmp_path / f"tou_{case}_out"
        w_in.mkdir()
        (w_in / "context.json").write_text(
            json.dumps(
                {
                    "schema": "ies.data-generator-input",
                    "schema_version": "1.0.0",
                    "target_dataset_id": 20,
                    "output_csv_dataset_id": "dataset_20",
                    "project_baseline": {
                        "resolution": resolution,
                        "start_year": 2025,
                        "operation_years": 2,
                        "scenario_mode": "single",
                        "step_duration_hours": step_hours,
                        "horizon_point_count": horizon,
                    },
                    "expected_output": {
                        "schema": "ies.device-data",
                        "resolution": resolution,
                        "source_mode": "data_full",
                        "columns": [{"name": "price", "unit": "CNY/kWh"}],
                    },
                    "resolved_references": [],
                }
            ),
            encoding="utf-8",
        )
        (w_in / "parameters.json").write_text(json.dumps(params), encoding="utf-8")
        return _run_plugin_script(gen_script, w_in, w_out), w_out

    # 1. Custom 30min schedule with negative price & annual escalation across year boundary
    proc_30, out_30 = _run_tou(
        "30min_neg",
        resolution="30min",
        step_hours=0.5,
        horizon=17520 + 48,
        params={"unit": "CNY/kWh", "periods": custom_periods, "annual_escalation": 0.1},
    )
    assert proc_30.returncode == 0, proc_30.stderr
    validate_stage_outputs("data_generator", out_30, produces=["ies.device-data@1.0.0"])
    vals_30 = [
        float(ln.split(",")[1])
        for ln in (out_30 / "output.csv").read_text(encoding="utf-8").splitlines()
        if ln and not ln.startswith("#") and not ln.startswith("step,")
    ]
    assert vals_30[0] == pytest.approx(0.25)        # 00:00 (wrap-around 23:30-06:30)
    assert vals_30[12] == pytest.approx(0.25)       # 06:00
    assert vals_30[13] == pytest.approx(0.60)       # 06:30
    assert vals_30[23] == pytest.approx(-0.15)      # 11:30 negative price preserved!
    assert vals_30[47] == pytest.approx(0.25)       # 23:30 wrap-around start
    assert vals_30[17520 + 23] == pytest.approx(-0.165)  # Year 2 escalated negative price

    # 2. 1h resolution rejects :30 boundaries
    proc_1h_bad, _ = _run_tou(
        "1h_halfhour",
        resolution="1h",
        step_hours=1.0,
        horizon=24,
        params={"unit": "CNY/kWh", "periods": custom_periods},
    )
    assert proc_1h_bad.returncode != 0
    assert ":30" in proc_1h_bad.stderr

    # 3. Migration <3.0.0 produces valid 6-period schedule accepted by generate.py
    m_in = tmp_path / "tou_mig_in"
    m_out = tmp_path / "tou_mig_out"
    m_in.mkdir()
    (m_in / "migration_request.json").write_text(
        json.dumps(
            {
                "from_version": "2.0.0",
                "to_version": "3.0.0",
                "parameters": {
                    "unit": "CNY/kWh",
                    "valley_price": 0.28,
                    "flat_price": 0.66,
                    "peak_price": 1.12,
                    "annual_escalation": 0.0,
                },
            }
        ),
        encoding="utf-8",
    )
    m_proc = _run_plugin_script(mig_script, m_in, m_out)
    assert m_proc.returncode == 0, m_proc.stderr
    migrated = json.loads((m_out / "migration_result.json").read_text(encoding="utf-8"))["parameters"]
    proc_mig, out_mig = _run_tou("migrated", resolution="1h", step_hours=1.0, horizon=24, params=migrated)
    assert proc_mig.returncode == 0, proc_mig.stderr
    validate_stage_outputs("data_generator", out_mig, produces=["ies.device-data@1.0.0"])


def test_market_validator_accepts_nullable_properties_and_minimum_ref_fallback() -> None:
    """Market validator accepts value: null, preserves null in summary, and checks min ref fallback."""
    from pies_market.device_validate import (
        build_device_summary,
        validate_device_model_file,
        validate_device_model_mapping,
    )

    doc = {
        "schema": "ies.device-model",
        "schema_version": "1.0.0",
        "device": {
            "id": "acme.device.null_market_test",
            "category": "boundary",
            "tier": "generic",
            "names": {"zh-CN": "市场可空测试", "en-US": "Market Nullable Test"},
        },
        "asset_origin": "existing",
        "properties": {
            "min_import_kw": {
                "value": None,
                "unit": "kW",
                "valid_range": {"minimum": 0, "maximum": 500},
            },
            "max_import_kw": {
                "value": None,
                "unit": "kW",
                "valid_range": {"minimum": 0, "maximum": 500},
            },
        },
        "interfaces": {
            "elec_out": {
                "type": "out",
                "carrier": "electricity",
                "unit": "kW",
                "valid_range": {
                    "minimum": {"property_ref": "min_import_kw"},
                    "maximum": {"property_ref": "max_import_kw"},
                },
            }
        },
        "equations": {"variables": {}, "relations": []},
        "regional_economics": {
            "CN": {
                "price_basis": "tax_inclusive",
                "energy_tariffs": {
                    "elec_out": {
                        "direction": "purchase",
                        "tax_category": "op_elec",
                        "pricing": {
                            "kind": "constant",
                            "value": {"value": "0.5", "unit": "CNY/kWh"},
                        },
                    }
                },
            }
        },
    }
    validated = validate_device_model_mapping(doc)
    summary = build_device_summary(validated)
    props_by_id = {p["id"]: p for p in summary["key_properties"]}
    assert props_by_id["min_import_kw"]["value"] is None
    assert props_by_id["max_import_kw"]["value"] is None

    # Negative minimum on referenced null property is rejected
    bad_doc = json.loads(json.dumps(doc))
    bad_doc["properties"]["min_import_kw"]["valid_range"]["minimum"] = -1
    with pytest.raises(MarketError, match="non-negative lower bound"):
        validate_device_model_mapping(bad_doc)

    # All 15 official generic r4 devices validate and expose null sizing properties in summary
    grid_doc = validate_device_model_file(
        MARKET_ROOT / "artifacts/ies/ies.device.grid_connection/r4/ies.device.grid_connection.device.yaml"
    )
    grid_summary = build_device_summary(grid_doc)
    grid_props = {p["id"]: p["value"] for p in grid_summary["key_properties"]}
    assert grid_props["max_import_power_kw"] is None
    assert grid_props["max_export_power_kw"] is None


def test_formula_data_generator_runtime_and_guards(tmp_path: Path) -> None:
    """`ies.data_generator.formula@1.0.0` evaluates equal-length formulas safely and rejects hazards."""
    from pies_market._contracts import validate_stage_outputs

    plugin_dir = MARKET_ROOT / "artifacts/ies/ies.data_generator.formula/1.0.0/plugin"
    gen_script = plugin_dir / "generate.py"

    # 1. Minimal test fixture matches expected/output.csv byte-for-byte
    min_out = tmp_path / "min_out"
    min_proc = _run_plugin_script(gen_script, plugin_dir / "tests/minimal/in", min_out)
    assert min_proc.returncode == 0, min_proc.stderr
    validate_stage_outputs("data_generator", min_out, produces=["ies.device-data@1.0.0"])
    assert (min_out / "output.csv").read_bytes() == (
        plugin_dir / "tests/minimal/expected/output.csv"
    ).read_bytes()

    def _run_formula(
        case: str,
        *,
        series: list[tuple[str, str, list[float], str, str]],
        expression: str,
        source_mode: str = "data_raw",
        resolution: str = "1h",
        step_hours: float = 1.0,
        start_year: int = 2025,
        horizon: int = 24,
        output_column: str = "result",
        output_unit: str = "kW",
    ) -> tuple[subprocess.CompletedProcess[str], Path]:
        w_in = tmp_path / f"formula_{case}_in"
        w_out = tmp_path / f"formula_{case}_out"
        (w_in / "inputs").mkdir(parents=True)
        resolved_refs: list[dict[str, object]] = []
        inputs_param: list[dict[str, object]] = []
        for idx, (alias, col, vals, ref_res, ref_mode) in enumerate(series):
            ds_id = 10 + idx
            csv_lines = [
                "# schema: ies.device-data",
                "# schema_version: 1.0.0",
                f"# dataset_id: ds_{ds_id}",
                f"# source_mode: {ref_mode}",
                f"# resolution: {ref_res}",
                f"# unit.{col}: kW",
                f"step,{col}",
                *[f"{i},{v}" for i, v in enumerate(vals)],
            ]
            (w_in / f"inputs/ref_{idx}.csv").write_text("\n".join(csv_lines) + "\n", encoding="utf-8")
            resolved_refs.append(
                {
                    "slot": f"ref_{idx}",
                    "param_path": f"inputs.{idx}.source",
                    "dataset_id": ds_id,
                    "column": col,
                    "schema": "ies.device-data",
                    "resolution": ref_res,
                    "source_mode": ref_mode,
                    "unit": "kW",
                    "row_count": len(vals),
                    "source_stage": "persisted",
                    "dataset_version_id": 100 + idx,
                    "input_path": f"/work/in/inputs/ref_{idx}.csv",
                }
            )
            inputs_param.append({"alias": alias, "source": {"dataset_id": ds_id, "column": col}})
        (w_in / "context.json").write_text(
            json.dumps(
                {
                    "schema": "ies.data-generator-input",
                    "schema_version": "1.0.0",
                    "target_dataset_id": 50,
                    "output_csv_dataset_id": "dataset_50",
                    "seed": None,
                    "project_baseline": {
                        "resolution": resolution,
                        "start_year": start_year,
                        "operation_years": 1,
                        "scenario_mode": "single",
                        "step_duration_hours": step_hours,
                        "horizon_point_count": horizon,
                    },
                    "expected_output": {
                        "schema": "ies.device-data",
                        "resolution": resolution,
                        "source_mode": source_mode,
                        "columns": [{"name": output_column, "unit": output_unit}],
                    },
                    "resolved_references": resolved_refs,
                }
            ),
            encoding="utf-8",
        )
        (w_in / "parameters.json").write_text(
            json.dumps(
                {
                    "inputs": inputs_param,
                    "expression": expression,
                    "output_column": output_column,
                    "output_unit": output_unit,
                }
            ),
            encoding="utf-8",
        )
        return _run_plugin_script(gen_script, w_in, w_out), w_out

    def _read_vals(out_dir: Path) -> list[float]:
        return [
            float(ln.split(",")[1])
            for ln in (out_dir / "output.csv").read_text(encoding="utf-8").splitlines()
            if ln and not ln.startswith("#") and not ln.startswith("step,")
        ]

    # 2. data_full synthesis with calendar variables (year, month, day_of_year, hour_of_day, step)
    proc_full, out_full = _run_formula(
        "full_calendar",
        series=[("a", "elec", [1.0] * 48, "1h", "data_full")],
        expression="year + month * 0.01 + day_of_year * 0.0001 + hour_of_day * 0.000001 + step * 0",
        source_mode="data_full",
        horizon=48,
        start_year=2024,
        output_column="cal_code",
        output_unit="1",
    )
    assert proc_full.returncode == 0, proc_full.stderr
    validate_stage_outputs("data_generator", out_full, produces=["ies.device-data@1.0.0"])
    vals_full = _read_vals(out_full)
    assert len(vals_full) == 48
    assert vals_full[0] == pytest.approx(2024.010100, abs=1e-6)
    assert vals_full[25] == pytest.approx(2024.010201, abs=1e-6)

    # 3. data_raw synthesis with clip, numeric/boolean if_else, and guarded div-by-zero / sqrt
    proc_raw, out_raw = _run_formula(
        "raw_clip_ifelse",
        series=[
            ("load", "elec", [10.0, 8.0, 12.0, 5.0], "1h", "data_raw"),
            ("pv", "solar", [0.0, 10.0, 0.0, 5.0], "1h", "data_raw"),
        ],
        expression="clip(if_else(pv > 0, load / pv, 0), 0, 1.5) + if_else(pv, 10, 0)",
        source_mode="data_raw",
        horizon=24,
    )
    assert proc_raw.returncode == 0, proc_raw.stderr
    validate_stage_outputs("data_generator", out_raw, produces=["ies.device-data@1.0.0"])
    assert _read_vals(out_raw) == pytest.approx([0.0, 10.8, 0.0, 11.0])

    # Guarded ternary IfExp + domain guard for sqrt / log / short-circuit and / or
    proc_guard, out_guard = _run_formula(
        "raw_ternary_guard",
        series=[("x", "val", [-4.0, 0.0, 4.0, 9.0], "1h", "data_raw")],
        expression=(
            "(sqrt(x) if x >= 0 else 0) "
            "+ if_else(x > 0 and 12 / x > 2, 100, 0) "
            "+ if_else(x <= 0 or 12 / x < 2, 0, 10) "
            "+ if_else(x > 0, log(x) - log(x), 0)"
        ),
        source_mode="data_raw",
        horizon=24,
    )
    assert proc_guard.returncode == 0, proc_guard.stderr
    assert _read_vals(out_guard) == pytest.approx([0.0, 0.0, 112.0, 3.0])

    # 4. Mixed-length rejection
    proc_len, _ = _run_formula(
        "mixed_len",
        series=[
            ("a", "elec", [1.0, 2.0, 3.0], "1h", "data_raw"),
            ("b", "solar", [1.0, 2.0], "1h", "data_raw"),
        ],
        expression="a + b",
    )
    assert proc_len.returncode != 0
    assert "length mismatch" in proc_len.stderr

    # 5. Resolution mismatch rejection
    proc_res, _ = _run_formula(
        "res_mismatch",
        series=[("a", "elec", [1.0, 2.0], "30min", "data_raw")],
        expression="a * 2",
        resolution="1h",
    )
    assert proc_res.returncode != 0
    assert "Resolution mismatch" in proc_res.stderr

    # 6. Numeric hazard rejections: div-by-zero, sqrt(-1), log(0), NaN/Inf
    for tag, expr in (
        ("div0", "a / 0"),
        ("sqrt_neg", "sqrt(a - 10)"),
        ("log_zero", "log(a - 1)"),
        ("pow_nan", "pow(-2, 0.5)"),
        ("exp_inf", "exp(1000)"),
    ):
        proc_haz, _ = _run_formula(
            f"haz_{tag}",
            series=[("a", "elec", [1.0, 2.0], "1h", "data_raw")],
            expression=expr,
        )
        assert proc_haz.returncode != 0, f"{tag} should fail"

    # 7. Disallowed AST rejections
    for tag, expr in (
        ("import", "__import__('os')"),
        ("attr", "a.__class__"),
        ("subscript", "a[0]"),
        ("comp", "[x for x in a]"),
    ):
        proc_ast, _ = _run_formula(
            f"ast_{tag}",
            series=[("a", "elec", [1.0, 2.0], "1h", "data_raw")],
            expression=expr,
        )
        assert proc_ast.returncode != 0, f"{tag} should fail"


def test_market_predefined_monthly_and_property_role_validation_and_summary() -> None:
    """Market validator accepts/rejects predefined mode='monthly' and exposes optional property role."""
    import copy

    from pies_market.device_validate import build_device_summary

    monthly_vals = [-8.0, -4.0, 3.0, 11.0, 18.0, 24.0, 29.0, 28.0, 21.0, 13.0, 5.0, -3.0]
    base_doc = {
        "schema": "ies.device-model",
        "schema_version": "1.0.0",
        "device": {
            "id": "acme.device.monthly_hp",
            "names": {"zh-CN": "月度热泵", "en-US": "Monthly HP"},
            "category": "conversion",
            "tier": "specialized",
        },
        "asset_origin": "new",
        "properties": {
            "rated_heat_kw": {"value": 500, "unit": "kW", "role": "sizing"},
            "cop": {"value": 3.4, "unit": "1", "role": "technical"},
            "t_ref": {"value": 20, "unit": "°C", "role": "constant"},
            "max_temp": {"value": 45, "unit": "°C"},
        },
        "interfaces": {
            "elec_in": {
                "type": "in",
                "carrier": "electricity",
                "unit": "kW",
                "valid_range": {"minimum": 0, "maximum": None},
            },
            "heat_out": {
                "type": "out",
                "carrier": "heat",
                "unit": "kW",
                "valid_range": {"minimum": 0, "maximum": {"property_ref": "rated_heat_kw"}},
            },
            "t_amb": {
                "type": "predefined",
                "carrier": "heat",
                "unit": "°C",
                "valid_range": {"minimum": -30, "maximum": {"property_ref": "max_temp"}},
            },
        },
        "equations": {
            "variables": {},
            "relations": [{"id": "r1", "expression": "heat_out[t] = elec_in[t] * cop"}],
        },
        "predefined_interfaces": {
            "t_amb": {"mode": "monthly", "values": monthly_vals},
        },
    }

    validated = validate_device_model_mapping(base_doc)
    summary = build_device_summary(validated)
    by_id = {p["id"]: p for p in summary["key_properties"]}
    assert by_id["rated_heat_kw"]["role"] == "sizing"
    assert by_id["cop"]["role"] == "technical"
    assert by_id["t_ref"]["role"] == "constant"
    assert "role" not in by_id["max_temp"]

    # Reject invalid role
    for bad_role in ("capacity", None, 42):
        bad = copy.deepcopy(base_doc)
        bad["properties"]["cop"]["role"] = bad_role
        with pytest.raises(MarketError):
            validate_device_model_mapping(bad)

    # Reject invalid monthly payloads (wrong length, bool, NaN/Inf, extra key)
    for bad_binding in (
        {"mode": "monthly", "values": [1.0] * 11},
        {"mode": "monthly", "values": [1.0] * 13},
        {"mode": "monthly", "values": [True] + [1.0] * 11},
        {"mode": "monthly", "values": [float("nan")] + [1.0] * 11},
        {"mode": "monthly", "values": [float("inf")] + [1.0] * 11},
        {"mode": "monthly", "values": [1.0] * 12, "extra": 1},
    ):
        bad = copy.deepcopy(base_doc)
        bad["predefined_interfaces"]["t_amb"] = bad_binding
        with pytest.raises(MarketError):
            validate_device_model_mapping(bad)

    # Reject out-of-range monthly (literal minimum & property_ref maximum)
    below_min = copy.deepcopy(base_doc)
    below_min["predefined_interfaces"]["t_amb"]["values"][0] = -31.0
    with pytest.raises(MarketError, match="out of valid_range"):
        validate_device_model_mapping(below_min)

    above_ref_max = copy.deepcopy(base_doc)
    above_ref_max["predefined_interfaces"]["t_amb"]["values"][6] = 46.0
    with pytest.raises(MarketError, match="out of valid_range"):
        validate_device_model_mapping(above_ref_max)
