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


def test_describe_dataset_columns_row_count_sources():
    from iesplan.dataset.dag import describe_dataset_columns

    raw_ds = SimpleNamespace(id=1, generator_recipe=None)
    raw_ver = SimpleNamespace(
        resolution="1h",
        units={"step": "-", "load": "kW"},
        quality_report={"schema": "ies.device-data", "source_mode": "data_raw", "row_count": 24},
    )
    assert describe_dataset_columns(raw_ds, raw_ver, horizon_points=8760).row_count == 24

    pending_full_ds = SimpleNamespace(
        id=2,
        generator_recipe={
            "declared_output": {
                "schema": "ies.device-data",
                "source_mode": "data_full",
                "resolution": "1h",
                "columns": [{"name": "load", "unit": "kW"}],
            }
        },
    )
    assert describe_dataset_columns(pending_full_ds, None, horizon_points=8760).row_count == 8760
    assert describe_dataset_columns(pending_full_ds, None, horizon_points=None).row_count is None


def test_validate_daily_schedule_periods_valid_and_errors():
    from iesplan.dataset.contracts import DataValidationError
    from iesplan.dataset.dag import validate_daily_schedule_periods, validate_generator_parameter_semantics

    # Valid wrap-around schedule including negative price
    valid_hourly = [
        {"label": "深谷", "start": "22:00", "end": "07:00", "price": -0.15},
        {"label": "平段", "start": "07:00", "end": "12:00", "price": 0.65},
        {"label": "峰段", "start": "12:00", "end": "22:00", "price": 1.15},
    ]
    validate_daily_schedule_periods(valid_hourly, field="periods", baseline_resolution="1h")

    # Valid 30-minute wrap-around schedule passes on 30min and 15min, rejected on 1h
    half_hour_wrap = [
        {"label": "深谷", "start": "23:30", "end": "06:30", "price": -0.2},
        {"label": "日间", "start": "06:30", "end": "23:30", "price": 0.8},
    ]
    validate_daily_schedule_periods(half_hour_wrap, field="periods", baseline_resolution="30min")
    validate_daily_schedule_periods(half_hour_wrap, field="periods", baseline_resolution="15min")
    with pytest.raises(DataValidationError, match=":30"):
        validate_daily_schedule_periods(half_hour_wrap, field="periods", baseline_resolution="1h")

    # Gap rejection
    with pytest.raises(DataValidationError, match="缺失时段"):
        validate_daily_schedule_periods(
            [
                {"start": "00:00", "end": "08:00", "price": 0.3},
                {"start": "10:00", "end": "24:00", "price": 0.8},
            ],
            field="periods",
            baseline_resolution="1h",
        )

    # Overlap rejection
    with pytest.raises(DataValidationError, match="重叠"):
        validate_daily_schedule_periods(
            [
                {"start": "00:00", "end": "14:00", "price": 0.5},
                {"start": "12:00", "end": "24:00", "price": 0.9},
            ],
            field="periods",
            baseline_resolution="1h",
        )

    # start == end and end == "00:00" rejections
    with pytest.raises(DataValidationError, match="不能相同"):
        validate_daily_schedule_periods(
            [{"start": "08:00", "end": "08:00", "price": 0.5}],
            field="periods",
            baseline_resolution="1h",
        )
    with pytest.raises(DataValidationError, match="结束时间"):
        validate_daily_schedule_periods(
            [{"start": "08:00", "end": "00:00", "price": 0.5}],
            field="periods",
            baseline_resolution="1h",
        )

    # Schema-driven dispatch via validate_generator_parameter_semantics
    schema = {
        "properties": {
            "periods": {
                "type": "array",
                "daily_schedule": {
                    "granularity_minutes": 30,
                    "require_exact_coverage": True,
                    "reject_sub_resolution_boundaries": True,
                },
            }
        }
    }
    validate_generator_parameter_semantics(
        schema,
        {"periods": valid_hourly},
        baseline_resolution="1h",
        target_descs={},
    )
    with pytest.raises(DataValidationError, match=":30"):
        validate_generator_parameter_semantics(
            schema,
            {"periods": half_hour_wrap},
            baseline_resolution="1h",
            target_descs={},
        )


def test_validate_period_multiple_of_source():
    from iesplan.dataset.contracts import DataValidationError
    from iesplan.dataset.dag import (
        DatasetColumnDescriptor,
        validate_generator_parameter_semantics,
        validate_period_multiple_of_source,
    )

    rule = {
        "enabled_field": "enable_periodic_growth",
        "period_field": "growth_period",
        "source_field": "source",
    }
    schema = {
        "period_multiple_of_source": rule,
        "properties": {"growth_period": {"type": "string", "default": "year"}},
    }
    descs = {
        1: DatasetColumnDescriptor(1, "ies.device-data", "data_raw", "1h", {"load": "kW"}, row_count=24),
        2: DatasetColumnDescriptor(2, "ies.device-data", "data_raw", "1h", {"load": "kW"}, row_count=168),
        3: DatasetColumnDescriptor(3, "ies.device-data", "data_full", "1h", {"load": "kW"}, row_count=8760),
    }

    # Exact multiples pass: 24 divides day/week/year; 168 divides week; 8760 divides year
    for ds_id, period in ((1, "day"), (1, "week"), (1, "year"), (2, "week"), (3, "year")):
        validate_generator_parameter_semantics(
            schema,
            {
                "source": {"dataset_id": ds_id, "column": "load"},
                "enable_periodic_growth": True,
                "growth_period": period,
            },
            baseline_resolution="1h",
            target_descs=descs,
        )

    # Non-multiple periods rejected: 8760 % 168 != 0 and 24 % 168 != 0
    for period in ("year", "day"):
        with pytest.raises(DataValidationError, match="整数倍"):
            validate_period_multiple_of_source(
                {
                    "source": {"dataset_id": 2, "column": "load"},
                    "enable_periodic_growth": True,
                    "growth_period": period,
                },
                rule=rule,
                baseline_resolution="1h",
                target_descs=descs,
            )

    # Disabled checkbox bypasses multiple check even when source does not divide period
    validate_generator_parameter_semantics(
        schema,
        {
            "source": {"dataset_id": 2, "column": "load"},
            "enable_periodic_growth": False,
            "growth_period": "year",
        },
        baseline_resolution="1h",
        target_descs=descs,
    )
