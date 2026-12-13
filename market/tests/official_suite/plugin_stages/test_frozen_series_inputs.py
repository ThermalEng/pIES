"""Frozen resources and predictions handed to the generator as normalized series."""

from __future__ import annotations

import json
import shutil
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from _compiler_testkit import HIGHS_MILP_PROVIDER
from _plugin_testkit import (
    StageIOError,
    load_safe_yaml,
    run_plugin,
    safe_work_in_subpath,
    validate_solver_bundle_dir,
    validate_stage_outputs,
    write_json_file,
    write_normalized_stage_input,
)
from conftest import OFFICIAL_PLUGIN_DIRS, REPO_ROOT
from device_testkit import validate_assembly_text
from iesplan.application.worker import FrozenSeriesInputs
from iesplan.computation import (
    CalculationConfig,
    MaterializedPriceSeries,
    MaterializedSeries,
    MaterializedSet,
    materialize_non_predictive_series,
    materialize_predicted_series,
)
from iesplan.computation.bundle import export_bundle_files
from iesplan.core.content import MemoryContent, read_content
from iesplan.finance import (
    EvaluationInput,
    PriceSeriesMeta,
    effective_from_yaml,
    emit_price_series_csv,
    expand_monthly_daily_prices,
    read_trusted_price_values,
)
from iesplan.modeling import build_math_contribution
from milp.highs_milp import GENERATOR_REF, SOLVER_REF
from stage_testkit import (
    OFFICIAL_NAIVE_PREDICTOR as NAIVE_PREDICTOR,
)
from stage_testkit import (
    OFFICIAL_NAIVE_PREDICTOR_REF as NAIVE_PREDICTOR_REF,
)

PLUGINS_ROOT = OFFICIAL_PLUGIN_DIRS["solver_highs"].parent
IESPLAN_SAMPLES = REPO_ROOT / "backend" / "iesplan" / "assembly" / "samples"


def _complete_materialized(base: MaterializedSet, predicted: tuple[MaterializedSeries, ...]) -> MaterializedSet:
    return MaterializedSet(
        operation_years=base.operation_years,
        series=(*base.series, *predicted),
        prices=base.prices,
        pending_predict=(),
    )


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


def _campus_with_tou_and_predict(
    tmp_path: Path,
) -> tuple[Any, dict[str, Any], dict[str, bytes], Any, Any, bytes]:
    samples_copy = tmp_path / "samples"
    shutil.copytree(IESPLAN_SAMPLES, samples_copy)

    load_csv = samples_copy / "data" / "campus_load.data.csv"
    load_csv.write_text(
        load_csv.read_text(encoding="utf-8").replace(
            "# source_mode: data_repeat", "# source_mode: data_predict", 1
        ),
        encoding="utf-8",
    )

    tou_oid = "sha256:" + "1" * 64
    source_text = (samples_copy / "valid" / "campus.assembly.yaml").read_text(encoding="utf-8")
    updated_text = source_text.replace(
        "      electricity_demand:\n"
        "        mode: data_repeat\n"
        "        path: data/campus_load.data.csv",
        "      electricity_demand:\n"
        "        mode: data_predict\n"
        "        path: data/campus_load.data.csv\n"
        "        target_type: load",
        1,
    ).replace(
        "          pricing:\n"
        "            kind: constant\n"
        "            value:\n"
        '              value: "0.7"\n'
        "              unit: CNY/kWh\n",
        "          pricing:\n"
        "            kind: time_series\n"
        "            mode: data_full\n"
        f"            ref: {tou_oid}\n"
        "            series_meta:\n"
        "              resolution: 1h\n"
        "              point_count: 8760\n"
        "              unit: CNY/kWh\n",
        1,
    )
    assert "mode: data_predict" in updated_text
    assert "kind: time_series" in updated_text

    artifact, models, resources, finance, evaluation = _load_campus_inputs(
        assembly_text=updated_text, samples_dir=samples_copy
    )
    tou_values = tuple(Decimal("0.65") if i % 24 < 12 else Decimal("0.95") for i in range(8760))
    tou_csv = emit_price_series_csv(
        PriceSeriesMeta(resolution="1h", unit="CNY/kWh"),
        tou_values,
    )
    return artifact, models, resources, finance, evaluation, tou_csv


def test_frozen_prices_and_prediction_reach_generator(tmp_path: Path) -> None:
    """Compare file handoff through the real stage entrypoints with the inline bundle."""
    artifact, models, resources, finance, evaluation, tou_csv = _campus_with_tou_and_predict(tmp_path)
    tou_pricing = json.loads(artifact.canonical_text)["devices"]["grid"]["economics"]["energy_tariffs"][
        "electricity_import"
    ]["pricing"]
    tou_ref = str(tou_pricing["ref"])
    tou_meta = tou_pricing["series_meta"]

    pred_entry = {
        "target": {"instance": "elec_load", "interface": "electricity_demand"},
        "algorithm": NAIVE_PREDICTOR_REF,
        "parameters": {},
    }
    config = CalculationConfig(
        mode="planning",
        predictions=(pred_entry,),
        generator=GENERATOR_REF,
        solver=SOLVER_REF,
        algorithm=None,
        evaluators=({"evaluator": "ies.evaluator.finance@1.2.0", "parameters": {}},),
        precision="medium",
        time_limit_seconds=600,
        options={"generator": {}, "solver": {}},
        seed=42,
        outputs=("solution", "metrics"),
    )

    base_mat = materialize_non_predictive_series(artifact, resources, operation_years=1)
    pending = base_mat.pending_predict[0]
    predicted_targets = materialize_predicted_series(
        artifact,
        resources,
        config.predictions,
        lambda ref: NAIVE_PREDICTOR if ref == NAIVE_PREDICTOR_REF else None,  # type: ignore[return-value]
        config.seed,
        operation_years=1,
    )
    pred_target = predicted_targets[0]
    direct_mat = _complete_materialized(
        MaterializedSet(
            operation_years=1,
            series=base_mat.series,
            pending_predict=base_mat.pending_predict,
            prices=(
                MaterializedPriceSeries(
                    price_id="grid__electricity_import",
                    point_count=8760,
                    resolution=str(tou_meta["resolution"]),
                    unit=str(tou_meta["unit"]),
                    values=read_trusted_price_values(tou_csv),
                    source={"kind": "price_series", "object_id": tou_ref},
                ),
            ),
        ),
        (
            MaterializedSeries(
                device=pred_target.device,
                interface=pred_target.interface,
                mode="data_predict",
                resolution="1h",
                point_count=len(pred_target.values),
                values=pred_target.values,
                source={"kind": "data_predict", "object_id": pred_target.history_object_id},
            ),
        ),
    )
    direct_bundle = HIGHS_MILP_PROVIDER.generate(
        artifact, models, direct_mat, finance, config, evaluation
    )

    pred_in = tmp_path / "pred_in"
    pred_out = tmp_path / "pred_out"
    (pred_in / "resources").mkdir(parents=True)
    from iesplan.computation.sequences import project_column

    (pred_in / "resources" / "load.csv").write_text(
        "value\n"
        + "\n".join(repr(v) for v in project_column(resources[str(pending["object_id"])], "electricity_demand"))
        + "\n",
        encoding="utf-8",
    )
    write_json_file(
        pred_in / "request.json",
        {
            "point_count": 8760,
            "seed": config.seed,
            "targets": [
                {
                    "instance": "elec_load",
                    "interface": "electricity_demand",
                    "target_type": str(pending["target_type"]),
                    "history_object_id": str(pending["object_id"]),
                    "history_csv_rel": "resources/load.csv",
                    "parameters": {},
                }
            ],
        },
    )
    run_plugin(
        manifest_path=PLUGINS_ROOT / "predictor_naive" / "plugin.yaml",
        work_in=pred_in,
        work_out=pred_out,
    )

    prediction, = json.loads((pred_out / "prediction.json").read_text(encoding="utf-8"))["predictions"]
    frozen = FrozenSeriesInputs(
        operation_years=1,
        fixed_resources={oid: MemoryContent(data) for oid, data in {**resources, tou_ref: tou_csv}.items()},
        predicted_series=(
            MaterializedSeries(
                device=prediction["instance"],
                interface=prediction["interface"],
                mode="data_predict",
                resolution="1h",
                point_count=8760,
                values=tuple(prediction["values"]),
                source={"kind": "data_predict", "object_id": prediction["history_object_id"]},
            ),
        ),
    )
    gen_in = tmp_path / "gen_in"
    gen_out = tmp_path / "gen_out"
    write_normalized_stage_input(
        gen_in,
        artifact=artifact,
        models=models,
        materialized=frozen,
        finance=finance,
        evaluation=evaluation,
        config=config,
    )
    run_plugin(
        manifest_path=PLUGINS_ROOT / "generator_highs_milp" / "plugin.yaml",
        work_in=gen_in,
        work_out=gen_out,
    )

    validate_stage_outputs("generator", gen_out)
    validate_solver_bundle_dir(gen_out / "bundle")
    for rel_path, content in export_bundle_files(direct_bundle).items():
        actual_bytes = (gen_out / "bundle" / rel_path).read_bytes()
        exp_bytes = read_content(content)
        if rel_path.endswith(".yaml"):
            assert load_safe_yaml(actual_bytes.decode("utf-8")) == load_safe_yaml(
                exp_bytes.decode("utf-8")
            )
        else:
            assert actual_bytes == exp_bytes


def test_frozen_series_inputs_monthly_daily_price_equivalence(tmp_path: Path) -> None:
    """`frozen_series_inputs` expands `monthly_daily` prices identically to in-process worker."""
    samples_copy = tmp_path / "samples"
    shutil.copytree(IESPLAN_SAMPLES, samples_copy)
    month_oids = {str(m): f"sha256:{m:064x}" for m in range(1, 13)}
    month_lines = "\n".join(
        f'              "{m}":\n'
        f"                ref: {oid}\n"
        "                series_meta:\n"
        "                  resolution: 1h\n"
        "                  point_count: 24\n"
        "                  unit: CNY/kWh"
        for m, oid in month_oids.items()
    )
    assembly_text = (samples_copy / "valid" / "campus.assembly.yaml").read_text(encoding="utf-8")
    assembly_text = assembly_text.replace(
        "          pricing:\n"
        "            kind: constant\n"
        "            value:\n"
        '              value: "0.7"\n'
        "              unit: CNY/kWh\n",
        "          pricing:\n"
        "            kind: monthly_daily\n"
        "            months:\n"
        f"{month_lines}\n",
        1,
    )
    assert "kind: monthly_daily" in assembly_text
    artifact, models, resources, finance, evaluation = _load_campus_inputs(
        assembly_text=assembly_text, samples_dir=samples_copy
    )
    month_csvs = {
        oid: emit_price_series_csv(
            PriceSeriesMeta(resolution="1h", unit="CNY/kWh"),
            tuple(Decimal(f"0.{50 + int(m):02d}") for _ in range(24)),
        )
        for m, oid in month_oids.items()
    }
    curves = {int(m): read_trusted_price_values(month_csvs[oid]) for m, oid in month_oids.items()}
    expanded = expand_monthly_daily_prices(curves, resolution="1h", start_year=2026, operation_years=1)
    config = CalculationConfig(
        mode="planning",
        predictions=(),
        generator=GENERATOR_REF,
        solver=SOLVER_REF,
        algorithm=None,
        evaluators=({"evaluator": "ies.evaluator.finance@1.2.0", "parameters": {}},),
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
        pending_predict=(),
        prices=(
            MaterializedPriceSeries(
                price_id="grid__electricity_import",
                point_count=len(expanded),
                resolution="1h",
                unit="CNY/kWh",
                values=expanded,
                source={"kind": "monthly_daily", "months": month_oids},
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
        predictions=(),
        generator=GENERATOR_REF,
        solver=SOLVER_REF,
        algorithm=None,
        evaluators=({"evaluator": "ies.evaluator.finance@1.2.0", "parameters": {}},),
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


def test_complete_materialized_preserves_prices_and_clears_pending() -> None:
    """`complete_materialized` appends predicted series, preserves prices, and clears pending."""
    price = MaterializedPriceSeries(
        price_id="p1",
        point_count=2,
        resolution="1h",
        unit="CNY/kWh",
        values=(0.5, 0.6),
        source={"kind": "price_series", "object_id": "oid-p1"},
    )
    base = MaterializedSet(
        operation_years=1,
        series=(),
        pending_predict=(
            {"device": "d1", "interface": "i1", "target_type": "load", "object_id": "oid-1"},
        ),
        prices=(price,),
    )
    pred = MaterializedSeries(
        device="d1",
        interface="i1",
        mode="data_predict",
        resolution="1h",
        point_count=2,
        values=(1.0, 2.0),
        source={"kind": "data_predict", "object_id": "oid-1"},
    )
    completed = _complete_materialized(base, (pred,))
    assert completed.operation_years == 1
    assert completed.series == (pred,)
    assert completed.pending_predict == ()
    assert completed.prices == (price,)
    assert json.loads(json.dumps(completed.to_dict()))["prices"][0]["price_id"] == "p1"
