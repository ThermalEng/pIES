from types import SimpleNamespace

import pytest

from iesplan.dataset.dag import (
    DatasetDagCycleError,
    compute_dataset_staleness,
    topological_sort_generators,
)


def node(i, parent=None):
    params = {"source": {"dataset_id": parent, "column": "load"}} if parent else {}
    recipe = {
        "plugin_ref": "acme.load@1.0.0",
        "parameters": params,
        "seed": 1,
        "reference_paths": list(params),
    }
    return SimpleNamespace(id=i, status="active", generator_recipe=recipe)


@pytest.mark.parametrize("nodes", [[node(1, 1)], [node(1, 2), node(2, 1)]])
def test_recipe_cycles(nodes):
    with pytest.raises(DatasetDagCycleError):
        topological_sort_generators(nodes)


def test_layer_order():
    assert topological_sort_generators([node(3), node(1, 2), node(2)]) == [2, 3, 1]


def test_staleness_propagation():
    root, child = node(1), node(2, 1)
    nodes = [child, root]
    assert compute_dataset_staleness(nodes, {}) == {1: "not_generated", 2: "not_generated"}
    latest = {
        n.id: SimpleNamespace(
            id=n.id + 10,
            provenance={
                "generator_generation": {
                    **n.generator_recipe,
                    "upstream_versions": {"1": 11} if n is child else {},
                }
            },
        )
        for n in nodes
    }
    assert compute_dataset_staleness(nodes, latest) == {1: "up_to_date", 2: "up_to_date"}
    root.generator_recipe["seed"] = 2
    assert compute_dataset_staleness(nodes, latest) == {1: "stale", 2: "stale"}


def test_static_columns_from_array_references_without_running_plugin():
    from iesplan.dataset.dag import (
        DatasetColumnDescriptor,
        derive_declared_output,
        normalize_and_extract_references,
        referenced_dataset_ids_from_recipe,
        validate_reference_compatibility,
    )

    field = {
        "type": "object",
        "data_reference": {
            "kind": "dataset_column",
            "unit_compatible_with": "kW",
            "allowed_modes": ["data_raw"],
        },
    }
    schema = {
        "properties": {
            "series_list": {"type": "array", "items": {"type": "object", "properties": {"source": field}}}
        }
    }
    params = {"series_list": [{"source": {"dataset_id": 5, "column": "power"}, "output_column": "load"}]}
    normalized, refs = normalize_and_extract_references(schema, params)
    assert normalized == params
    desc = DatasetColumnDescriptor(5, "ies.device-data", "data_raw", "1h", {"power": "MW"})
    (ref,) = refs
    assert ref.param_path == "series_list.0.source"
    recipe = {"parameters": normalized, "reference_paths": [ref.param_path]}
    assert referenced_dataset_ids_from_recipe(recipe) == (5,)
    validate_reference_compatibility(ref, desc)
    contract = {
        "schema": "ies.device-data",
        "source_mode": "data_full",
        "kind": "from_references",
        "source_param": "series_list",
    }
    declared = derive_declared_output(contract, normalized, refs, {5: desc}, baseline_resolution="1h")
    assert declared["columns"] == [{"name": "load", "unit": "MW"}]


def test_price_output_uses_parameter_unit():
    from iesplan.dataset.dag import derive_declared_output

    output = derive_declared_output(
        {
            "schema": "ies.device-data",
            "source_mode": "data_full",
            "kind": "fixed_columns",
            "columns": [{"name": "price", "unit": {"from_param": "unit"}}],
        },
        {"unit": "CNY/kWh"},
        [],
        {},
        baseline_resolution="30min",
    )
    assert output == {
        "schema": "ies.device-data",
        "source_mode": "data_full",
        "resolution": "30min",
        "columns": [{"name": "price", "unit": "CNY/kWh"}],
    }


@pytest.mark.parametrize("unit, expected", [("kg/h", "t/s"), ("元/MWh", "CNY/kWh"), ("kW/kW", "%")])
def test_reference_compatible_compound_dimensions(unit, expected):
    from iesplan.dataset.dag import (
        DatasetColumnDescriptor,
        normalize_and_extract_references,
        validate_reference_compatibility,
    )

    schema = {"properties": {"source": {
        "type": "object",
        "data_reference": {"kind": "dataset_column", "unit_compatible_with": expected},
    }}}
    _, (ref,) = normalize_and_extract_references(schema, {"source": {"dataset_id": 7, "column": "value"}})
    desc = DatasetColumnDescriptor(7, "ies.device-data", "data_full", "1h", {"value": unit})
    validate_reference_compatibility(ref, desc)
