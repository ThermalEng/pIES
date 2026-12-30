"""Focused tests for market contract parity, official immutability, and PR trust lanes."""

from __future__ import annotations

import copy
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from pies_market import (
    MarketValidationError,
    check_market_pr,
    export_official_artifacts,
    load_strict_yaml,
    validate_device_model_mapping,
)
from pies_market._contracts import (
    MAX_DEVICE_PACKAGE_ENTRIES,
    MarketError,
    pack_device_package,
)

MARKET_ROOT = Path(__file__).resolve().parents[1]


def _copy_market(dest: Path) -> Path:
    return shutil.copytree(
        MARKET_ROOT,
        dest,
        ignore=shutil.ignore_patterns(".git", "dist", "__pycache__", ".pytest_cache", ".ruff_cache"),
    )


def test_device_equation_grammar_cycle_and_package_limits(tmp_path: Path) -> None:
    """P1: Market device validator aligns equation grammar, LHS arity, cycles, and package limits."""
    sample_path = MARKET_ROOT / "artifacts/ies/ies.device.heat_pump/r4/ies.device.heat_pump.device.yaml"
    base_doc = load_strict_yaml(sample_path, label="heat_pump")
    assert (
        validate_device_model_mapping(base_doc, allow_user_namespace=False)["device"]["id"]
        == "ies.device.heat_pump"
    )

    invalid_exprs = (
        ("1 = heat_out[t]", "LHS must reference 1 or 2 variables"),
        ("heat_out[t] + electricity_in[t] + cop = 0", "LHS must reference 1 or 2 variables"),
        ("heat_out[t] = electricity_in[t] = cop", "single '='"),
        ("heat_out[t] = ", "empty side"),
        ("heat_out[t] = abs(electricity_in[t])", "forbids function call"),
        ("heat_out[t] = electricity_in[t]; 1", "illegal character"),
        ("heat_out[t] = electricity_in[t+1] * cop", "forbids future reference"),
        ("heat_out[t] = electricity_in[t-2] * cop", "forbids deep past reference"),
    )
    for expr, pattern in invalid_exprs:
        bad = copy.deepcopy(base_doc)
        bad["equations"]["relations"][0]["expression"] = expr
        with pytest.raises(MarketValidationError, match=pattern):
            validate_device_model_mapping(bad, allow_user_namespace=False)

    cyc = copy.deepcopy(base_doc)
    cyc["equations"]["variables"] = {"v1": {"unit": "kW"}, "v2": {"unit": "kW"}}
    cyc["equations"]["relations"].extend(
        [
            {"id": "c1", "expression": "v1[t] = v2[t]"},
            {"id": "c2", "expression": "v2[t] = v1[t]"},
        ]
    )
    with pytest.raises(MarketValidationError, match="circular dependency"):
        validate_device_model_mapping(cyc, allow_user_namespace=False)

    mkt = _copy_market(tmp_path / "pkg_limit_market")
    dev_dir = mkt / "artifacts/ies/ies.device.heat_pump/r4"
    assets_dir = dev_dir / "assets"
    assets_dir.mkdir(exist_ok=True)
    svg_body = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10">'
        '<rect width="10" height="10"/></svg>\n'
    )
    for i in range(MAX_DEVICE_PACKAGE_ENTRIES):
        (assets_dir / f"extra_{i:03d}.svg").write_text(svg_body, encoding="utf-8")
    with pytest.raises(MarketValidationError, match="exceeds max entries"):
        check_market_pr(mkt)
    with pytest.raises(MarketError, match="exceeds max entries"):
        pack_device_package(dev_dir, device_id="ies.device.heat_pump", output_path=tmp_path / "out.zip")


def test_official_immutability_in_check_pr_and_export(tmp_path: Path) -> None:
    """P1: Official ies.* published versions are immutable in both check_pr and export_official."""
    repo = _copy_market(tmp_path / "official_immut_git")

    def git(*args: str) -> None:
        proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=False)
        assert proc.returncode == 0, f"git {args} failed: {proc.stderr}"

    git("init", "-b", "main")
    git("config", "user.email", "ci@ies.local")
    git("config", "user.name", "CI")
    git("add", ".")
    git("commit", "-m", "initial")

    git("checkout", "-b", "mutate-official", "main")
    hp_readme = repo / "artifacts/ies/ies.device.heat_pump/r3/README.md"
    hp_readme.write_text("# Mutated Official README\n", encoding="utf-8")
    git("commit", "-am", "mutate official r3")
    with pytest.raises(MarketValidationError, match="immutable"):
        check_market_pr(repo, base_ref="main")

    git("checkout", "-b", "delist-official", "main")
    hp_meta = repo / "artifacts/ies/ies.device.heat_pump/r4/meta.yaml"
    meta_txt = hp_meta.read_text(encoding="utf-8")
    if "delisted:" in meta_txt:
        meta_txt = meta_txt.replace("delisted: false", "delisted: true")
    else:
        meta_txt = meta_txt + "delisted: true\n"
    hp_meta.write_text(meta_txt, encoding="utf-8")
    git("commit", "-am", "delist official r4")
    assert check_market_pr(repo, base_ref="main")["ok"] is True

    target = tmp_path / "export_target"
    first = export_official_artifacts(MARKET_ROOT, target, verify=False, docker_selftest=False)
    assert first["ok"] is True and first["unchanged_count"] == 0
    second = export_official_artifacts(MARKET_ROOT, target, verify=False, docker_selftest=False)
    assert second["ok"] is True and second["unchanged_count"] == first["exported_count"]

    (target / "artifacts/ies/ies.device.heat_pump/r3/README.md").write_text(
        "# Tampered Target\n", encoding="utf-8"
    )
    with pytest.raises(MarketValidationError, match="immutable"):
        export_official_artifacts(MARKET_ROOT, target, verify=False, docker_selftest=False)


def test_export_official_allows_delist_only_and_rejects_relist_or_mutation(tmp_path: Path) -> None:
    """Phase 0: export_official allows delisted false->true only; re-listing or other edits fail."""
    src_market = _copy_market(tmp_path / "src_market")
    target = tmp_path / "dst_market"
    art_id = "ies.evaluator.carbon"
    ver = "1.0.0"

    # Initial export with delisted: false
    first = export_official_artifacts(
        src_market, target, artifact_ids=[art_id], verify=False, docker_selftest=False
    )
    assert first["ok"] is True
    assert first["exported"][0]["unchanged"] is False

    # 1) delisted: false -> true (only field changed) succeeds and updates target meta.yaml
    src_meta = src_market / "artifacts/ies" / art_id / ver / "meta.yaml"
    orig_meta_text = src_meta.read_text(encoding="utf-8")
    assert "delisted: false" in orig_meta_text
    delisted_meta_text = orig_meta_text.replace("delisted: false", "delisted: true")
    src_meta.write_text(delisted_meta_text, encoding="utf-8")

    delisted_res = export_official_artifacts(
        src_market, target, artifact_ids=[art_id], verify=False, docker_selftest=False
    )
    assert delisted_res["ok"] is True
    assert delisted_res["exported"][0]["unchanged"] is False
    assert delisted_res["exported"][0]["delisted_updated"] is True
    dst_meta = target / "artifacts/ies" / art_id / ver / "meta.yaml"
    assert load_strict_yaml(dst_meta, label="dst_meta")["delisted"] is True

    # 2) Re-exporting already-delisted artifact is a no-op unchanged
    idem = export_official_artifacts(
        src_market, target, artifact_ids=[art_id], verify=False, docker_selftest=False
    )
    assert idem["ok"] is True and idem["unchanged_count"] == 1

    # 3) Re-listing (delisted: true -> false) MUST be rejected as immutable
    src_meta.write_text(orig_meta_text, encoding="utf-8")
    with pytest.raises(MarketValidationError, match="immutable"):
        export_official_artifacts(
            src_market, target, artifact_ids=[art_id], verify=False, docker_selftest=False
        )

    # 4) Mutating another meta.yaml field alongside delisted: false -> true MUST be rejected
    target2 = tmp_path / "dst_market_meta_mut"
    export_official_artifacts(
        src_market, target2, artifact_ids=[art_id], verify=False, docker_selftest=False
    )
    src_meta.write_text(
        delisted_meta_text.replace("description: ", "description: Mutated "),
        encoding="utf-8",
    )
    with pytest.raises(MarketValidationError, match="immutable"):
        export_official_artifacts(
            src_market, target2, artifact_ids=[art_id], verify=False, docker_selftest=False
        )

    # 5) Mutating a non-meta file alongside delisted: false -> true MUST be rejected
    src_meta.write_text(delisted_meta_text, encoding="utf-8")
    readme = src_market / "artifacts/ies" / art_id / ver / "plugin/README.md"
    readme.write_text(readme.read_text(encoding="utf-8") + "\nextra\n", encoding="utf-8")
    with pytest.raises(MarketValidationError, match="immutable"):
        export_official_artifacts(
            src_market, target2, artifact_ids=[art_id], verify=False, docker_selftest=False
        )


def test_pr_trust_boundary_lanes_fork_and_actor_checks(tmp_path: Path) -> None:
    """P1: Distinguish trusted gateway submission PRs from maintainer direct PRs."""
    repo = _copy_market(tmp_path / "trust_boundary_git")
    seed_dev_dir = MARKET_ROOT / "artifacts/ies/ies.device.solar_pv_sample/r4"
    seed_meta_text = (seed_dev_dir / "meta.yaml").read_text(encoding="utf-8").replace(
        "revision: 4", "revision: 1"
    )
    seed_yaml_text = (seed_dev_dir / "ies.device.solar_pv_sample.device.yaml").read_text(
        encoding="utf-8"
    )

    def git(*args: str) -> None:
        proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=False)
        assert proc.returncode == 0, f"git {args} failed: {proc.stderr}"

    git("init", "-b", "main")
    git("config", "user.email", "ci@ies.local")
    git("config", "user.name", "CI")
    git("add", ".")
    git("commit", "-m", "initial")

    git("checkout", "-b", "submit/acme.device.pump-r1", "main")
    (repo / "publishers.yaml").write_text(
        'schema: ies.publishers\nschema_version: "1.0.0"\n'
        'publishers:\n  acme:\n    email: "vendor@acme.org"\n    status: active\n',
        encoding="utf-8",
    )
    acme_r1 = repo / "artifacts/acme/acme.device.pump/r1"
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
    (acme_r1 / "README.md").write_text("# ACME Pump\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "submit acme pump r1")

    sub_body = (
        "Automated submission.\n\n```json\n"
        + json.dumps(
            {
                "schema": "ies.market-submission",
                "schema_version": "1.0.0",
                "kind": "device_model",
                "artifact_id": "acme.device.pump",
                "publisher": "acme",
                "revision": 1,
                "maintainer_email": "vendor@acme.org",
                "package_filename": "acme.device.pump-r1.device.zip",
                "sha256": "0" * 64,
            },
            indent=2,
        )
        + "\n```\n"
    )

    res = check_market_pr(
        repo,
        base_ref="main",
        pr_head_ref="submit/acme.device.pump-r1",
        pr_body=sub_body,
        pr_head_repo="ThermalEng/pIES-Market",
        pr_base_repo="ThermalEng/pIES-Market",
        pr_author="pies-market-bot",
        trusted_gateway_actors="pies-market-bot,ThermalEng",
    )
    assert res["ok"] is True and res["pr_lane"] == "gateway_submission"

    with pytest.raises(MarketValidationError, match="same repository"):
        check_market_pr(
            repo,
            base_ref="main",
            pr_head_ref="submit/acme.device.pump-r1",
            pr_body=sub_body,
            pr_head_repo="attacker/pIES-Market",
            pr_base_repo="ThermalEng/pIES-Market",
        )

    with pytest.raises(MarketValidationError, match="trusted gateway actors"):
        check_market_pr(
            repo,
            base_ref="main",
            pr_head_ref="submit/acme.device.pump-r1",
            pr_body=sub_body,
            pr_head_repo="ThermalEng/pIES-Market",
            pr_base_repo="ThermalEng/pIES-Market",
            pr_author="random-user",
            trusted_gateway_actors="pies-market-bot",
        )

    with pytest.raises(MarketValidationError, match="canonical pattern"):
        check_market_pr(
            repo,
            base_ref="main",
            pr_head_ref="submit/wrong-branch-name",
            pr_body=sub_body,
            pr_head_repo="ThermalEng/pIES-Market",
            pr_base_repo="ThermalEng/pIES-Market",
        )

    with pytest.raises(MarketValidationError, match="External fork PRs"):
        check_market_pr(
            repo,
            base_ref="main",
            pr_head_ref="feat/manual-upload",
            pr_body="Manual PR",
            pr_head_repo="outsider/pIES-Market",
            pr_base_repo="ThermalEng/pIES-Market",
            pr_author_association="NONE",
        )
    with pytest.raises(MarketValidationError, match="maintainer association"):
        check_market_pr(
            repo,
            base_ref="main",
            pr_head_ref="feat/manual-upload",
            pr_body="Manual PR",
            pr_head_repo="ThermalEng/pIES-Market",
            pr_base_repo="ThermalEng/pIES-Market",
            pr_author_association="CONTRIBUTOR",
        )

    direct_res = check_market_pr(
        repo,
        base_ref="main",
        pr_head_ref="chore/official-update",
        pr_body="Maintainer update",
        pr_head_repo="ThermalEng/pIES-Market",
        pr_base_repo="ThermalEng/pIES-Market",
        pr_author="ThermalEng",
        pr_author_association="OWNER",
    )
    assert direct_res["ok"] is True and direct_res["pr_lane"] == "maintainer_direct"


def test_yaml12_scalars_on_off_and_leading_zero_int() -> None:
    """YAML 1.2 Core scalars: on/off stay str, 012/0o12/0x10 parse as int, anchors/aliases rejected."""
    from pies_market._contracts import SafeYamlError, load_safe_yaml

    doc = load_safe_yaml("tags: [on, off, yes, no]\ndec: 012\noct: 0o12\nhex: 0x10\n")
    assert doc["tags"] == ["on", "off", "yes", "no"]
    assert all(isinstance(t, str) for t in doc["tags"])
    assert doc["dec"] == 12
    assert doc["oct"] == 10
    assert doc["hex"] == 16

    with pytest.raises(SafeYamlError, match="anchors are forbidden"):
        load_safe_yaml("a: &base\n  x: 1\nb: *base\n")
    with pytest.raises(SafeYamlError, match="aliases are forbidden"):
        load_safe_yaml("a: *missing\n")


def test_equation_decimal_constant_and_variable_valid_range() -> None:
    """Decimal constants like 0.5 are allowed; variable valid_range minimum > maximum is rejected."""
    sample_path = MARKET_ROOT / "artifacts/ies/ies.device.heat_pump/r4/ies.device.heat_pump.device.yaml"
    base_doc = load_strict_yaml(sample_path)

    good_doc = copy.deepcopy(base_doc)
    good_doc["equations"]["relations"][0]["expression"] = "heat_out[t] = 0.5 * electricity_in[t] * cop"
    validate_device_model_mapping(good_doc)

    bad_dec = copy.deepcopy(base_doc)
    bad_dec["equations"]["relations"][0]["expression"] = "heat_out[t] = 0.5.3 * electricity_in[t] * cop"
    with pytest.raises(MarketValidationError, match="illegal character"):
        validate_device_model_mapping(bad_dec)

    bad_range = copy.deepcopy(base_doc)
    bad_range["equations"]["variables"] = {
        "tmp_var": {
            "unit": "kW",
            "valid_range": {"minimum": 100, "maximum": 10},
        }
    }
    with pytest.raises(MarketValidationError, match="minimum .* > maximum"):
        validate_device_model_mapping(bad_range)


def test_historical_plugin_compat_syntax_valid_without_pinning_current_version(
    tmp_path: Path,
) -> None:
    """Market registry validation checks compatibility.pies syntax, not CURRENT_PIES_VERSION."""
    from pies_market._contracts import validate_plugin_package

    seed_plugin = MARKET_ROOT / "artifacts" / "ies" / "ies.algorithm.economic_dispatch" / "1.1.1" / "plugin"
    hist_dir = tmp_path / "hist_plugin"
    shutil.copytree(seed_plugin, hist_dir)
    manifest_path = hist_dir / "plugin.yaml"
    orig_text = manifest_path.read_text(encoding="utf-8")
    assert ">=1.9.0,<3.0.0" in orig_text

    # Historical plugin targeting older pIES <1.8.0 still passes static registry validation.
    manifest_path.write_text(
        orig_text.replace(">=1.9.0,<3.0.0", ">=1.0.0,<1.8.0"),
        encoding="utf-8",
    )
    validated = validate_plugin_package(hist_dir)
    assert validated["manifest"]["compatibility"]["pies"] == ">=1.0.0,<1.8.0"

    # Malformed syntax is still rejected.
    manifest_path.write_text(
        orig_text.replace(">=1.9.0,<3.0.0", "not-a-semver"),
        encoding="utf-8",
    )
    with pytest.raises(MarketError, match="Invalid compatibility.pies clause"):
        validate_plugin_package(hist_dir)


def test_public_unit_vocabulary_parity_accepts_celsius_and_rejects_degc() -> None:
    """Single-source public unit vocabulary accepts °C/℃/C and rejects unregistered degC."""
    from pies_market.device_validate import is_known_unit, parse_unit_dims

    assert is_known_unit("°C") is True
    assert is_known_unit("℃") is True
    assert is_known_unit("C") is True
    assert parse_unit_dims("°C") == {"temperature": 1}
    assert is_known_unit("degC") is False

    sample_path = MARKET_ROOT / "artifacts/ies/ies.device.heat_pump/r4/ies.device.heat_pump.device.yaml"
    base_doc = load_strict_yaml(sample_path, label="heat_pump")

    ok_doc = copy.deepcopy(base_doc)
    ok_doc["properties"]["rated_temperature"] = {"value": 60, "unit": "°C"}
    validate_device_model_mapping(ok_doc, allow_user_namespace=False)

    bad_doc = copy.deepcopy(base_doc)
    bad_doc["properties"]["rated_temperature"] = {"value": 60, "unit": "degC"}
    with pytest.raises(MarketValidationError, match="degC"):
        validate_device_model_mapping(bad_doc, allow_user_namespace=False)


def test_market_projects_math_model_and_validates_bundle_math_model(tmp_path: Path) -> None:
    """Slice 1/3: index projects math_model; check_market_pr requires it on active official plugins."""
    from pies_market._contracts import _validate_against_schema, validate_stage_outputs
    from pies_market.build_index import build_market_index
    from pies_market.check_pr import check_market_pr, scan_and_validate_artifacts

    # 1. check_pr + build_index project math_model for active official generator & solvers into index.json.
    publishers_doc = load_strict_yaml(MARKET_ROOT / "publishers.yaml", label="publishers.yaml")
    entries = scan_and_validate_artifacts(MARKET_ROOT, publishers_doc=publishers_doc)
    by_key = {(e.id, str(e.version)): e for e in entries}
    assert by_key[("ies.generator.milp", "1.0.0")].math_model is not None
    assert by_key[("ies.generator.milp", "1.0.0")].math_model["problem_type"] == "milp"
    assert by_key[("ies.solver.highs", "1.16.3")].math_model is not None
    assert "sos1" in by_key[("ies.solver.highs", "1.16.3")].math_model["supported_capabilities"]
    assert by_key[("ies.solver.highspy_ref", "1.2.0")].math_model is not None
    assert "sos1" not in by_key[("ies.solver.highspy_ref", "1.2.0")].math_model["supported_capabilities"]

    dist = tmp_path / "dist"
    index_doc = build_market_index(MARKET_ROOT, dist, generated_at="2026-12-29T00:00:00Z")
    _validate_against_schema(index_doc, "market-index-1.0.0.schema.json", "index.json")
    idx_by_id = {item["id"]: item for item in index_doc["artifacts"]}
    assert idx_by_id["ies.generator.milp"]["math_model"]["problem_type"] == "milp"
    assert idx_by_id["ies.solver.highs"]["math_model"]["supported_problem_types"] == ["lp", "milp"]
    assert "sos1" in idx_by_id["ies.solver.highs"]["math_model"]["supported_capabilities"]
    assert idx_by_id["ies.solver.highspy_ref"]["math_model"]["supported_problem_types"] == ["lp", "milp"]
    assert "sos1" not in idx_by_id["ies.solver.highspy_ref"]["math_model"]["supported_capabilities"]
    assert "math_model" not in idx_by_id["ies.evaluator.finance"]

    # 1b. Active official generator or solver missing math_model MUST be rejected by check_market_pr.
    import yaml as _yaml

    for rel_manifest, expected_kind in (
        ("artifacts/ies/ies.generator.milp/1.0.0/plugin/plugin.yaml", "generator"),
        ("artifacts/ies/ies.solver.highs/1.16.3/plugin/plugin.yaml", "solver"),
        ("artifacts/ies/ies.solver.highspy_ref/1.2.0/plugin/plugin.yaml", "solver"),
    ):
        bad_repo = _copy_market(tmp_path / f"missing_mm_{expected_kind}_{rel_manifest.split('/')[2]}")
        manifest_file = bad_repo / rel_manifest
        doc = _yaml.safe_load(manifest_file.read_text(encoding="utf-8"))
        del doc["math_model"]
        manifest_file.write_text(_yaml.safe_dump(doc, sort_keys=False, allow_unicode=True), encoding="utf-8")
        with pytest.raises(MarketValidationError, match="must declare math_model"):
            check_market_pr(bad_repo, docker_selftest=False)

    # 2. validate_stage_outputs validates bundle.yaml math_model schema & generator closure.
    out_dir = tmp_path / "gen_out"
    (out_dir / "bundle" / "input").mkdir(parents=True)
    bundle_yaml = (
        'schema: ies.solver-bundle\n'
        'schema_version: "1.0.0"\n'
        'bundle:\n'
        '  generator: ies.generator.milp@1.0.0\n'
        '  contract: ies.solver-bundle.mps@1.0.0\n'
        'math_model:\n'
        '  problem_type: milp\n'
        '  required_capabilities:\n'
        '    - linear_objective\n'
        '    - linear_constraints\n'
        'inputs:\n'
        '  - path: input/problem.mps\n'
        '    media_type: text/plain\n'
        'outputs:\n'
        '  - path: output/primal_solution.json\n'
        '    media_type: application/json\n'
        '    required: true\n'
        'extensions: {}\n'
    )
    (out_dir / "bundle" / "bundle.yaml").write_text(bundle_yaml, encoding="utf-8")
    validate_stage_outputs("generator", out_dir)
    validate_stage_outputs("generator", out_dir, generator_has_math_model=True)

    # Invalid math_model value fails schema check.
    bad_mm_yaml = bundle_yaml.replace("problem_type: milp", "problem_type: unknown")
    (out_dir / "bundle" / "bundle.yaml").write_text(bad_mm_yaml, encoding="utf-8")
    with pytest.raises(MarketError):
        validate_stage_outputs("generator", out_dir)

    # Legacy bundle without math_model passes for legacy generator, fails if generator declared math_model.
    legacy_yaml = bundle_yaml.split("math_model:")[0] + "inputs:" + bundle_yaml.split("inputs:")[1]
    (out_dir / "bundle" / "bundle.yaml").write_text(legacy_yaml, encoding="utf-8")
    validate_stage_outputs("generator", out_dir)
    with pytest.raises(MarketError, match="math_model"):
        validate_stage_outputs("generator", out_dir, generator_has_math_model=True)
