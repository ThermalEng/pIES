"""P1-S1: reproducible Docker baseline and public generator/adapter regressions.

Run (only inside the repository's existing Docker test container):
    python -m pytest -vv -ra --log-cli-level=WARNING tests/test_p1_compiler_s1.py
The P1_S1_BASELINE JSON log is a measured one-year synthetic input, not a
claimed before/after improvement or a customer case.
"""
from __future__ import annotations

import copy
import json
import logging
import resource
import time
import tracemalloc
from dataclasses import replace
from unittest.mock import patch

import pytest
from _compiler_testkit import HIGHS_MILP_PROVIDER, make_project_builder
from bundle_testkit import materialized_file
from bundle_testkit import mps_columns as _mps_column_names
from iesplan.assembly.contracts import ValidatedAssemblyArtifact, ValidationReceipt
from iesplan.computation import MaterializedSet, build_registry
from iesplan.computation.sequences import materialize_non_predictive_series
from legacy_solve_testkit import (
    SOLUTION_PATH,
    evaluate_bundle_expressions,
    read_bundle_records,
    restore_bundle_solution,
)
from legacy_solve_testkit import (
    succeeded_receipt as _receipt,
)
from milp import highs_milp as generator
from milp import project
from test_highs_milp_provider import _campus_inputs
from test_project_model import HEATER_YAML, POINTS, _contribution, _inputs


@pytest.fixture(scope="module")
def measured_generate():
    """One generate, instrumented at the actual build/writer/metadata boundaries."""
    inputs = _campus_inputs()
    stages = {}
    captured = {}
    # reset_peak() is useful for stage-local peaks but erases its previous
    # high water. Preserve each interval high water before every reset and
    # aggregate them to cover the *entire* generate call.
    memory_peaks = {"whole_generate": 0}
    original_new = project._new_builder_from_normalized
    original_build = generator.build_project_model_package_from_normalized
    original_metadata = generator._variable_map_header_bytes

    def capture_builder(*args, **kwargs):
        builder = original_new(*args, **kwargs)
        captured["builder"] = builder
        original_expand = builder._expand_instance

        def assert_collection_barrier(inst, statics):
            # Executed in the REAL public generate path before the first
            # time column or conditional conversion is emitted.
            assert builder.inventory.sealed
            assert builder.analysis is not None
            assert builder.analysis.relations("objective")
            assert len(builder.inventory.relations) == sum(
                len(model.relations) for model in builder.models.values()
            )
            captured["barrier_checks"] = captured.get("barrier_checks", 0) + 1
            return original_expand(inst, statics)

        builder._expand_instance = assert_collection_barrier
        return builder

    def measure(label, fn):
        def wrapped(*args, **kwargs):
            # Capture uninstrumented work between the previous stage and this
            # one before restarting a stage-local high-water interval.
            _current, preceding_peak = tracemalloc.get_traced_memory()
            memory_peaks["whole_generate"] = max(
                memory_peaks["whole_generate"], preceding_peak,
            )
            tracemalloc.reset_peak()
            start = time.perf_counter()
            result = fn(*args, **kwargs)
            elapsed_ms = (time.perf_counter() - start) * 1000
            _current, peak = tracemalloc.get_traced_memory()
            memory_peaks["whole_generate"] = max(
                memory_peaks["whole_generate"], peak,
            )
            stages[label] = {
                "wall_ms": round(elapsed_ms, 3),
                "traced_peak_bytes": peak,
            }
            if label == "model_and_recovery_declarations":
                captured["model"] = result[0]
            return result
        return wrapped

    tracemalloc.start()
    try:
        start = time.perf_counter()
        with (
            patch.object(project, "_new_builder_from_normalized", capture_builder),
            patch.object(generator, "build_project_model_package_from_normalized",
                         measure("model_and_recovery_declarations", original_build)),
            patch.object(generator, "_variable_map_header_bytes",
                         measure("metadata_serialization", original_metadata)),
        ):
            bundle = HIGHS_MILP_PROVIDER.generate(*inputs)
            sizes = {}
            for path, content in bundle.files.items():
                label = "mps_write" if path == generator.PROBLEM_PATH else "parameter_records"
                if path == generator.PARAMETERS_PATH:
                    sizes[path] = sum(len(chunk) for chunk in content.iter_chunks())
                else:
                    sizes[path] = measure(label, lambda content=content: sum(
                        len(chunk) for chunk in content.iter_chunks()))()
        total_ms = (time.perf_counter() - start) * 1000
        _current, last_interval_peak = tracemalloc.get_traced_memory()
        total_peak = max(memory_peaks["whole_generate"], last_interval_peak)
    finally:
        tracemalloc.stop()

    model = captured["model"]
    from iesplan.computation import export_bundle_files
    files = export_bundle_files(bundle)
    baseline = {
        "fixture": "assembly/samples/valid/campus.assembly.yaml (public synthetic)",
        "measurement_note": "wall time includes tracemalloc tracing overhead",
        "rss_note": "ru_maxrss is the cumulative Pytest-process high-water mark; not isolated generate RSS",
        "generator": generator.GENERATOR_REF,
        "points": captured["builder"].point_count,
        "columns": len(model.variables),
        "rows": len(model.constraints),
        "row_nonzeros": sum(len(r.expression.terms) for r in model.constraints),
        "objective_nonzeros": len(model.objective.terms),
        "mps_bytes": sizes[generator.PROBLEM_PATH],
        "metadata_bytes": sum(size for path, size in sizes.items() if path != generator.PROBLEM_PATH),
        "bundle_bytes": sum(sum(len(chunk) for chunk in content.iter_chunks()) for content in files.values()),
        "total_wall_ms": round(total_ms, 3),
        "bundle_assembly_and_checks_ms": round(
            max(0, total_ms - sum(v["wall_ms"] for v in stages.values())), 3,
        ),
        "full_generate_traced_peak_bytes": total_peak,
        "pytest_process_cumulative_peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        "stages": stages,
    }
    logging.warning("P1_S1_BASELINE %s", json.dumps(baseline, sort_keys=True))
    inventory = captured["builder"].inventory
    # Same public campus input and measured trace as S1, *not* a second
    # generate. Collection/analysis are included in the build-stage wall time.
    logging.warning("P1_S2_BASELINE %s", json.dumps({
        **baseline,
        "semantic_relation_count": len(inventory.operations),
        "technical_relation_family_count": len(inventory.relations),
        "relations_by_domain": {
            kind: sum(op.kind == kind for op in inventory.operations)
            for kind in sorted({op.kind for op in inventory.operations})
        },
        "conditional_phase_order": captured["builder"].analysis.conversion_phases(),
        "collection_analysis_timing_note":
            "Included in model_and_recovery_declarations; not separately instrumented",
    }, sort_keys=True))
    return bundle, captured["builder"], baseline


def test_reproducible_generator_measurement(measured_generate):
    bundle, builder, data = measured_generate
    assert data["points"] == 8760
    assert data["rows"] and data["columns"] and data["row_nonzeros"]
    assert data["mps_bytes"] == len(materialized_file(bundle, generator.PROBLEM_PATH))
    assert set(data["stages"]) == {
        "model_and_recovery_declarations", "mps_write", "metadata_serialization", "parameter_records",
    }
    assert data["total_wall_ms"] > 0
    assert data["full_generate_traced_peak_bytes"] >= max(
        stage["traced_peak_bytes"] for stage in data["stages"].values()
    )
    assert "assembly_sha256" not in data
    assert builder.inventory.relations  # AST-based, not deferred builder callbacks
    assert builder.inventory.sealed
    assert builder.analysis is not None
    assert builder.analysis.conversion_phases()[-1] == "objective"


def test_s2_complete_source_collection_and_cross_domain_usage(measured_generate):
    _bundle, builder, _data = measured_generate
    inventory, analysis = builder.inventory, builder.analysis
    assert inventory.sealed
    assert len(inventory.all_relations) == len(inventory.relations) + len(inventory.operations)
    kinds = {op.kind for op in inventory.operations}
    assert {"bus", "objective", "annual_cash"} <= kinds
    assert len(analysis.relations("annual_cash")) == builder.evaluation.operation_years
    demand_meters = sum(
        1
        for dev in builder.devices.values()
        if dev.get("asset_origin") == "existing"
        for entry in ((dev.get("economics") or {}).get("energy_tariffs") or {}).values()
        if isinstance(entry, dict) and entry.get("max_capacity_charge") is not None
    )
    assert len(analysis.relations("demand")) == demand_meters * len(builder._vat_month_spans())
    assert len(analysis.relations("vat")) == len(builder.finance.credit_pools)
    assert len(analysis.relations("income")) == (1 if builder.finance.income_tax.enabled else 0)
    for op in analysis.relations("tariff"):
        spec = op.payload
        symbol = f"{spec.instance}.{spec.interface}"
        assert op.identity in analysis.uses[symbol]
        assert inventory.symbols[symbol].role == "flow"
    for kind in ("construction_item", "maintenance_item"):
        for op in analysis.relations(kind):
            assert op.output_symbols
            for symbol in op.input_symbols:
                assert op.identity in analysis.uses[symbol]
    # Neither the internal source relations nor the usage index are serialized
    # into the current public Bundle/ComputeResult protocol.


def test_source_inventory_stays_internal_with_minimal_persisted_sources(measured_generate):
    bundle, builder, _ = measured_generate
    inventory = builder.inventory
    assert inventory.symbols and inventory.outputs and inventory.relations
    assert len(inventory.property_bindings) >= 1
    for family in inventory.relations:
        assert family.domain.kind == "step"
        assert family.domain.count == builder.point_count
        assert family.source.instance_id in builder.devices
        assert family.source.model_id == builder.models[family.source.instance_id].device_id
        assert family.source.relation_id == family.relation.id
        assert family.relation.ast.lhs_root is not None
        assert family.relation.ast.rhs_root is not None
        assert family.referenced_symbols
        for local in family.known_coefficients:
            key = ("step_duration" if local == "step_duration"
                   else f"{family.source.instance_id}.{local}")
            assert key in inventory.coefficients  # never misclassify a planning decision
    for sym in inventory.symbols.values():
        assert sym.source.field_path
    metadata = json.loads(materialized_file(bundle, generator.PARAMETERS_PATH))
    # S4 publishes only the approved source projection, never the compiler IR.
    assert "compiler_inventory" not in metadata
    assert metadata["model_sources"]["schema"] == "ies.model-sources"
    assert set(metadata["model_sources"]) == {"schema", "schema_version", "sources", "groups", "outputs"}


def test_public_generate_adapter_reuses_one_bundle_mapping(measured_generate):
    """Synthetic full primal checks mapping only; actual solve stays in Docker integration tests."""
    bundle, _builder, _ = measured_generate
    names = _mps_column_names(materialized_file(bundle, generator.PROBLEM_PATH))
    params = read_bundle_records(bundle)
    series = next(
        s for s in params["step_series"] if s["columns"] and not s["columns"][0].startswith("<")
    )
    first_column = series["columns"][0]
    values = [42.0 if name == first_column else 0.0 for name in names]
    solution = "\n".join([
        "HIGHS_SOLUTION_V1",
        "model_status: HighsModelStatus.kOptimal",
        "has_feasible_solution: true",
        "objective_value: 0.0",
        "best_bound: 0.0",
        "relative_gap: 0.0",
        f"num_columns: {len(names)}",
        "primal:",
        *(f"{i}: {value}" for i, value in enumerate(values)),
        "",
    ]).encode()
    cr, eng_sol = restore_bundle_solution(
        bundle, _receipt(bundle=bundle), {SOLUTION_PATH: solution},
    )
    assert cr.math_status == "solved"
    assert eng_sol["series"][series["series_id"]]["instance_id"] == series["instance_id"]
    exprs = evaluate_bundle_expressions(bundle, {SOLUTION_PATH: solution})
    variable = next(v for v in exprs["variables"] if v["name"] == first_column)
    assert eng_sol["series"][series["series_id"]]["values"][0] == pytest.approx(
        variable["value"],
    )
    assert "annual_net_flows" in params["financial_facts"]
    assert "annual_operation" in params["financial_facts"]
    assert eng_sol["model_sources"] == params["model_sources"]


def test_two_instances_planned_initial_and_varying_steps():
    """Instance order, fixed-vs-planned state and step coefficients are independent."""
    artifact, models, _materialized, finance, config, evaluation = _inputs()
    doc = json.loads(artifact.canonical_text)
    doc["devices"]["heater2"] = copy.deepcopy(doc["devices"]["heater1"])
    doc["devices"]["heater2"]["properties"] = {
        "efficiency": {"value": 0.8, "unit": "1"},
    }
    doc["devices"]["tank2"] = copy.deepcopy(doc["devices"]["tank1"])
    doc["devices"]["tank2"].pop("economics", None)
    doc["devices"]["tank2"]["properties"] = {
        "soc0": {"value": 0.75, "unit": "1"},
        "rated_kw": {"value": 70, "unit": "kW"},
    }
    doc["planning"]["variables"]["soc_plan"] = {
        "device_ref": "tank1", "parameter": "soc0",
        "lower_bound": "0", "upper_bound": "1", "unit": "1",
    }
    models = {**models, "heater2": _contribution(HEATER_YAML),
              "tank2": models["tank1"]}

    def setup(document):
        art = ValidatedAssemblyArtifact(
            canonical_text=json.dumps(document), receipt=ValidationReceipt(),
        )
        materialized = materialize_non_predictive_series(
            art, {}, operation_years=1,
        )
        series = tuple(
            replace(s, values=(5.0, 7.0) + s.values[2:])
            if (s.device, s.interface) == ("tank1", "flow") else s
            for s in materialized.series
        )
        return art, MaterializedSet(
            operation_years=materialized.operation_years,
            series=series,
            pending_predict=materialized.pending_predict,
            prices=materialized.prices,
        )

    art, series = setup(doc)
    builder = make_project_builder(art, models, series, finance, evaluation)
    model, _units, _objective_unit = builder.build()
    rows = {row.name: row for row in model.constraints}
    def coefficients(row):
        return {key[0]: value for key, value in row.expression.terms}
    first = rows["tank1__soc_step__t0"]
    assert coefficients(first) == {
        "tank1__soc__t0": 1.0, "soc_plan": -1.0,
    }
    assert first.expression.constant == pytest.approx(-5000.0)
    fixed = rows["tank2__soc_step__t0"]
    assert coefficients(fixed) == {"tank2__soc__t0": 1.0}
    assert fixed.expression.constant == pytest.approx(-5000.75)
    assert rows["tank1__soc_step__t1"].expression.constant == pytest.approx(-7000.0)
    assert coefficients(rows["heater1__conversion__t0"])["heater1__electricity_in__t0"] == pytest.approx(-0.9)
    assert coefficients(rows["heater2__conversion__t0"])["heater2__electricity_in__t0"] == pytest.approx(-0.8)
    assert sum(v.name == "soc_plan" for v in model.variables) == 1
    assert builder.inventory.property_bindings[("tank1", "soc0")] == "soc_plan"
    assert "tank1.soc0" not in builder.inventory.coefficients
    assert builder.inventory.property_bindings[("tank2", "soc0")] != "soc_plan"

    reversed_doc = copy.deepcopy(doc)
    reversed_doc["devices"] = dict(reversed(tuple(doc["devices"].items())))
    reversed_art, reversed_series = setup(reversed_doc)
    # The reordered case also uses the same PUBLIC provider generate boundary,
    # not a second/private runtime model or an adapter-side reconstruction.
    public_config = replace(config, generator=generator.GENERATOR_REF)
    provider = build_registry((HIGHS_MILP_PROVIDER,)).resolve(public_config)
    forward_bundle = provider.generate(
        art, models, series, finance, public_config, evaluation,
    )
    bundle = provider.generate(
        reversed_art, dict(reversed(tuple(models.items()))), reversed_series,
        finance, public_config, evaluation,
    )
    forward_mps = materialized_file(forward_bundle, generator.PROBLEM_PATH)
    reversed_mps = materialized_file(bundle, generator.PROBLEM_PATH)
    if reversed_mps != forward_mps:
        raise AssertionError(
            f"reordered MPS mismatch ({len(reversed_mps)} vs {len(forward_mps)} bytes)"
        )
    metadata = read_bundle_records(bundle)
    assert "soc_plan" in metadata["unit_map"]
    assert len(next(s["columns"] for s in metadata["step_series"]
                    if s["series_id"] == "tank1.soc")) == POINTS
    assert len(next(s["columns"] for s in metadata["step_series"]
                    if s["series_id"] == "tank2.soc")) == POINTS
    assert metadata["financial_facts"]["annual_net_flows"]
