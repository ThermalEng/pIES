"""Frozen resources handed to the generator as normalized series."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from _compiler_testkit import HIGHS_MILP_PROVIDER
from _plugin_testkit import (
    StageIOError,
    load_safe_yaml,
    run_plugin,
    safe_work_in_subpath,
    write_normalized_stage_input,
)
from conftest import OFFICIAL_PLUGIN_DIRS, REPO_ROOT
from device_testkit import validate_assembly_text
from iesplan.computation import (
    CalculationConfig,
    MaterializedPriceSeries,
    MaterializedSet,
    materialize_non_predictive_series,
)
from iesplan.computation.bundle import export_bundle_files
from iesplan.computation.sequences import project_column
from iesplan.core.content import read_content
from iesplan.finance import (
    EvaluationInput,
    effective_from_yaml,
)
from iesplan.modeling import build_math_contribution
from milp.highs_milp import GENERATOR_REF, SOLVER_REF

PLUGINS_ROOT = OFFICIAL_PLUGIN_DIRS["solver_highs"].parent
IESPLAN_SAMPLES = REPO_ROOT / "backend" / "iesplan" / "assembly" / "samples"


def _collect_resources(doc: dict[str, Any], samples_dir: Path) -> dict[str, bytes]:
    found: set[str] = set()

    def walk(node: object) -> None:
        if isinstance(node, dict):
            content = node.get("content")
            if isinstance(content, dict) and "object_id" in content:
                found.add(str(content["object_id"]))
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(doc.get("devices") or {})
    resources: dict[str, bytes] = {}
    for oid in sorted(found):
        rel = oid[5:] if oid.startswith("file:") else oid
        resources[oid] = (samples_dir / rel).read_bytes()
    return resources


def _load_campus_inputs(*, assembly_text: str | None = None, samples_dir: Path = IESPLAN_SAMPLES):
    text = assembly_text or (samples_dir / "valid" / "campus.assembly.yaml").read_text(
        encoding="utf-8"
    )
    validated = validate_assembly_text(text, package_dir=samples_dir)
    assert validated.ok, [(d.code, d.params) for d in validated.diagnostics if d.blocking]
    artifact = validated.artifact

    from iesplan.devices import document_from_assembly_node

    doc = json.loads(artifact.canonical_text)
    models = {}
    for inst, dev in doc["devices"].items():
        built = build_math_contribution(document_from_assembly_node(inst, dev))
        assert built.ok, (inst, built.diagnostics)
        models[inst] = built.contribution
    finance = effective_from_yaml(
        (samples_dir / "finance" / "campus.effective-finance.yaml").read_text(
            encoding="utf-8"
        )
    )
    resources = _collect_resources(doc, samples_dir)
    evaluation = EvaluationInput(
        evaluation_years=1,
        construction_period=0,
        operation_years=1,
        discount_rate=0.08,
        construction_payments=(),
    )
    return artifact, models, resources, finance, evaluation


def test_frozen_series_inputs_time_series_price_equivalence(tmp_path: Path) -> None:
    """`frozen_series_inputs` hands full-horizon `time_series` prices identically to in-process worker."""
    samples_copy = tmp_path / "samples"
    shutil.copytree(IESPLAN_SAMPLES, samples_copy)
    price_oid = f"sha256:{1:064x}"
    price_csv = (
        "# schema: ies.device-data\n"
        "# schema_version: 1.0.0\n"
        "# dataset_id: campus_price\n"
        "# source_mode: data_full\n"
        "# resolution: 1h\n"
        "# unit.price: CNY/kWh\n"
        "step,price\n"
        + "".join(f"{h},0.{50 + (h % 12):02d}\n" for h in range(8760))
    ).encode("utf-8")
    (samples_copy / "data" / "campus_price.csv").write_bytes(price_csv)
    assembly_text = (samples_copy / "valid" / "campus.assembly.yaml").read_text(encoding="utf-8")
    assembly_text = assembly_text.replace(
        "          pricing:\n"
        "            kind: constant\n"
        "            value:\n"
        '              value: "0.7"\n'
        "              unit: CNY/kWh\n",
        "          pricing:\n"
        "            kind: time_series\n"
        "            mode: data_full\n"
        "            path: data/campus_price.csv\n"
        "            column: price\n",
        1,
    )
    assert "kind: time_series" in assembly_text
    artifact, models, resources, finance, evaluation = _load_campus_inputs(
        assembly_text=assembly_text, samples_dir=samples_copy
    )
    expanded = tuple(
        project_column(price_csv, "price", column="price", target_unit=None, resolution="1h")
    )
    config = CalculationConfig(
        mode="planning",
        generator=GENERATOR_REF,
        solver=SOLVER_REF,
        algorithm=None,
        evaluators=({"evaluator": "ies.evaluator.finance@1.3.1", "parameters": {}},),
        precision="medium",
        time_limit_seconds=600,
        options={"generator": {}, "solver": {}},
        seed=0,
        outputs=("solution", "metrics"),
    )

    base_mat = materialize_non_predictive_series(artifact, resources, operation_years=1)
    direct_mat = MaterializedSet(
        operation_years=1,
        series=base_mat.series,
        prices=(
            MaterializedPriceSeries(
                price_id="grid__electricity_import",
                point_count=len(expanded),
                resolution="1h",
                unit="CNY/kWh",
                values=expanded,
                source={
                    "kind": "price_series",
                    "mode": "data_full",
                    "object_id": price_oid,
                    "instance": "grid",
                    "interface": "electricity_import",
                },
            ),
        ),
    )
    direct_bundle = HIGHS_MILP_PROVIDER.generate(
        artifact, models, direct_mat, finance, config, evaluation
    )

    gen_in = tmp_path / "gen_in"
    gen_out = tmp_path / "gen_out"
    write_normalized_stage_input(
        gen_in,
        artifact=artifact,
        models=models,
        materialized=direct_mat,
        finance=finance,
        evaluation=evaluation,
        config=config,
    )
    run_plugin(
        manifest_path=PLUGINS_ROOT / "generator_highs_milp" / "plugin.yaml",
        work_in=gen_in,
        work_out=gen_out,
    )
    for rel_path, content in export_bundle_files(direct_bundle).items():
        actual_bytes = (gen_out / "bundle" / rel_path).read_bytes()
        exp_bytes = read_content(content)
        if rel_path.endswith(".yaml"):
            assert load_safe_yaml(actual_bytes.decode("utf-8")) == load_safe_yaml(
                exp_bytes.decode("utf-8")
            )
        else:
            assert actual_bytes == exp_bytes


@pytest.mark.parametrize(
    "bad_rel",
    ["", ".", "../secret", "/etc/passwd", "objects/../../etc/passwd", "objects\\foo"],
)
def test_frozen_series_inputs_rejects_unsafe_relative_subpath(tmp_path: Path, bad_rel: str) -> None:
    """`safe_work_in_subpath` rejects path traversal, empty, or absolute paths."""
    with pytest.raises(StageIOError):
        safe_work_in_subpath(tmp_path, bad_rel, "fixed_resources['obj']")


def test_frozen_series_inputs_missing_object_fails_visibly(tmp_path: Path) -> None:
    """A missing normalized CSV fails at the generator entrypoint."""
    artifact, models, _resources, finance, evaluation = _load_campus_inputs()
    config = CalculationConfig(
        mode="planning",
        generator=GENERATOR_REF,
        solver=SOLVER_REF,
        algorithm=None,
        evaluators=({"evaluator": "ies.evaluator.finance@1.3.1", "parameters": {}},),
        precision="medium",
        time_limit_seconds=600,
        options={"generator": {}, "solver": {}},
        seed=0,
        outputs=("solution", "metrics"),
    )
    gen_in = tmp_path / "gen_in"
    gen_out = tmp_path / "gen_out"
    mat_ok = materialize_non_predictive_series(artifact, _resources, operation_years=1)
    write_normalized_stage_input(
        gen_in,
        artifact=artifact,
        models=models,
        materialized=mat_ok,
        finance=finance,
        evaluation=evaluation,
        config=config,
    )
    deleted = 0
    for p in (gen_in / "series").rglob("*.csv"):
        p.unlink()
        deleted += 1
    assert deleted > 0
    with pytest.raises(StageIOError, match="FileNotFoundError|No such file"):
        run_plugin(
            manifest_path=PLUGINS_ROOT / "generator_highs_milp" / "plugin.yaml",
            work_in=gen_in,
            work_out=gen_out,
        )
