"""Streaming parameter record & SparseModel tests migrated from backend/tests/test_content_pipeline.py."""

from __future__ import annotations

import gc
import weakref

import pytest
from test_compact_final_matrix import _public_model

from iesplan.computation.errors import ComputationUnavailableError
from iesplan.computation.generators.matrix import SparseModel
from iesplan.computation.generators.parameters import parameter_chunks, parameter_records


def test_parameter_records_keep_solver_positions_identity_and_sum_order():
    model = SparseModel.from_public(_public_model())
    terms = {"fixed": 1e16, "x": -1e16, "z": 1.0}
    node = {"constant": 0.0, "terms": terms}
    other = {"constant": 0.0, "terms": dict(terms)}
    components = {
        "a": dict(node, unit="CNY", caliber="cash"),
        "b": dict(node, unit="CNY", caliber="cash"),
        "c": dict(other, unit="CNY", caliber="cash"),
    }
    series = (
        {
            "series_id": "state",
            "instance_id": "dev",
            "variable_id": "s",
            "unit": "1",
            "columns": ("z", "x", "fixed"),
        },
    )
    facts = {"amount": node, "same": node}
    sources = {"groups": [], "sources": {}, "outputs": []}
    units = {"fixed": "1", "x": "1", "z": "1"}
    records = list(parameter_records(model, units, components, series, facts, sources))
    assert not any(row[0] in ("epigraph", "epigraph_flows", "epigraph_end") for row in records)
    assert len([row for row in records if row[0] == "expression"]) == 2
    references = [row[-1] for row in records if row[0] == "component"]
    assert references == [0, 0, 1]
    positions = next(row[1] for row in records if row[0] == "positions")
    assert positions == [5, 4, 0]


@pytest.mark.parametrize("close_early", [False, True])
def test_parameter_stream_releases_facts_without_cyclic_gc(close_early):
    class Terms(dict):
        pass

    def stream():
        terms = Terms(fixed=1.0)
        facts = {"amount": {"constant": 0.0, "terms": terms}}
        records = parameter_records(
            SparseModel.from_public(_public_model()), {}, {}, (), facts, {"groups": []}
        )
        return records, weakref.ref(terms)

    was_enabled = gc.isenabled()
    gc.disable()
    try:
        records, terms_ref = stream()
        for record in records:
            if close_early and record[0] == "expression":
                records.close()
                break
        assert terms_ref() is None
    finally:
        if was_enabled:
            gc.enable()


def test_parameter_records_epigraph_tightness_check():
    model = SparseModel.from_public(_public_model())
    epigraphs = (("fixed", ("z", "x")),)
    records = list(
        parameter_records(
            model, {"fixed": "1"}, {}, (), {}, {"groups": []}, epigraphs=epigraphs
        )
    )
    tags = [row[0] for row in records]
    assert ["epigraph", "epigraph_flows", "epigraph_end"] == [
        tag for tag in tags if tag.startswith("epigraph")
    ]
    pos = {name: model.column_position(name) for name in ("fixed", "z", "x")}
    assert next(row for row in records if row[0] == "epigraph") == ["epigraph", pos["fixed"]]
    assert next(row for row in records if row[0] == "epigraph_flows") == [
        "epigraph_flows",
        [pos["z"], pos["x"]],
    ]


def test_parameter_record_emission_cooperates_with_existing_stop_probe():
    model = SparseModel.from_public(_public_model())
    with pytest.raises(ComputationUnavailableError) as error:
        list(parameter_chunks(model, {}, {}, (), {}, {"groups": []}, stop=lambda: "cancelled"))
    assert error.value.reason == "cancelled"
