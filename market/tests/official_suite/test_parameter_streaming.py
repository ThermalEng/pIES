"""Streaming parameter record & SparseModel tests migrated from backend/tests/test_content_pipeline.py."""

from __future__ import annotations

import gc
import weakref

import pytest
from iesplan.computation.stage_inputs import resolve_unit_spec
from milp.highs_milp import target_parameter_chunks, target_parameter_records
from milp.matrix import SparseModel
from milp.normalized_input import ComputationUnavailableError, UnitTable
from test_compact_final_matrix import _public_model


def _unit_table() -> UnitTable:
    return UnitTable({"1": resolve_unit_spec("1")})


def test_parameter_records_keep_solver_positions_identity_and_sum_order():
    model = SparseModel.from_public(_public_model())
    terms = {"fixed": 1e16, "x": -1e16, "z": 1.0}
    node = {"constant": 0.0, "terms": terms}
    other = {"constant": 0.0, "terms": dict(terms)}
    series = (
        {
            "series_id": "state",
            "instance_id": "dev",
            "variable_id": "s",
            "unit": "1",
            "columns": ("z", "x", "fixed"),
        },
    )
    facts = {"construction_units": [], "amount": node, "same": node, "distinct": other}
    sources = {"groups": [], "sources": {}, "outputs": []}
    units = {"fixed": "1", "x": "1", "z": "1"}
    records = list(target_parameter_records(model, units, series, facts, sources, _unit_table()))
    assert not any(
        row[0] in ("epigraph", "epigraph_flows", "epigraph_end", "component")
        for row in records
    )
    assert len([row for row in records if row[0] == "expression"]) == 2
    emitted_facts = next(row[1] for row in records if row[0] == "facts")
    assert emitted_facts["amount"] == {"expression": 0}
    assert emitted_facts["same"] == {"expression": 0}
    assert emitted_facts["distinct"] == {"expression": 1}
    positions = next(row[1] for row in records if row[0] == "positions")
    assert positions == [5, 4, 0]


@pytest.mark.parametrize("close_early", [False, True])
def test_parameter_stream_releases_facts_without_cyclic_gc(close_early):
    class Terms(dict):
        pass

    def stream():
        terms = Terms(fixed=1.0)
        facts = {"construction_units": [], "amount": {"constant": 0.0, "terms": terms}}
        records = target_parameter_records(
            SparseModel.from_public(_public_model()),
            {},
            (),
            facts,
            {"groups": []},
            _unit_table(),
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


def test_parameter_record_emission_cooperates_with_existing_stop_probe():
    model = SparseModel.from_public(_public_model())
    with pytest.raises(ComputationUnavailableError) as error:
        list(
            target_parameter_chunks(
                model,
                {},
                (),
                {"construction_units": []},
                {"groups": []},
                _unit_table(),
                stop=lambda: "cancelled",
            )
        )
    assert error.value.reason == "cancelled"
