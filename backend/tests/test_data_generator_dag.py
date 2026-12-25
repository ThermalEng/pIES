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


def test_derive_declared_output_from_references_source_mode_and_param_column_name():
    from iesplan.dataset.contracts import DataValidationError
    from iesplan.dataset.dag import (
        DatasetColumnDescriptor,
        derive_declared_output,
        normalize_and_extract_references,
    )

    schema = {
        "properties": {
            "inputs": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "alias": {"type": "string"},
                        "source": {
                            "type": "object",
                            "data_reference": {
                                "kind": "dataset_column",
                                "allowed_modes": ["data_raw", "data_full"],
                            },
                        },
                    },
                },
            }
        }
    }
    contract = {
        "schema": "ies.device-data",
        "source_mode": {"from_references": "inputs"},
        "kind": "fixed_columns",
        "columns": [
            {"name": {"from_param": "output_column"}, "unit": {"from_param": "output_unit"}}
        ],
    }
    params = {
        "inputs": [
            {"alias": "load", "source": {"dataset_id": 10, "column": "elec"}},
            {"alias": "pv", "source": {"dataset_id": 11, "column": "solar"}},
        ],
        "output_column": "net_load",
        "output_unit": "kW",
    }
    norm, refs = normalize_and_extract_references(schema, params)

    # All data_full with matching horizon_points -> data_full
    full_descs = {
        10: DatasetColumnDescriptor(
            10, "ies.device-data", "data_full", "1h", {"elec": "kW"}, row_count=8760
        ),
        11: DatasetColumnDescriptor(
            11, "ies.device-data", "data_full", "1h", {"solar": "kW"}, row_count=8760
        ),
    }
    out_full = derive_declared_output(
        contract, norm, refs, full_descs, baseline_resolution="1h", horizon_points=8760
    )
    assert out_full == {
        "schema": "ies.device-data",
        "resolution": "1h",
        "source_mode": "data_full",
        "columns": [{"name": "net_load", "unit": "kW"}],
    }

    # Any data_raw input -> data_raw
    raw_descs = {
        10: DatasetColumnDescriptor(10, "ies.device-data", "data_raw", "1h", {"elec": "kW"}, row_count=24),
        11: DatasetColumnDescriptor(11, "ies.device-data", "data_raw", "1h", {"solar": "kW"}, row_count=24),
    }
    out_raw = derive_declared_output(
        contract, norm, refs, raw_descs, baseline_resolution="1h", horizon_points=8760
    )
    assert out_raw["source_mode"] == "data_raw"

    # data_full with row_count != horizon_points -> data_raw
    stale_horizon_descs = {
        10: DatasetColumnDescriptor(
            10, "ies.device-data", "data_full", "1h", {"elec": "kW"}, row_count=8760
        ),
        11: DatasetColumnDescriptor(
            11, "ies.device-data", "data_full", "1h", {"solar": "kW"}, row_count=8760
        ),
    }
    out_mismatch_horizon = derive_declared_output(
        contract, norm, refs, stale_horizon_descs, baseline_resolution="1h", horizon_points=17520
    )
    assert out_mismatch_horizon["source_mode"] == "data_raw"

    # Reserved column name "step" and invalid unit rejected
    with pytest.raises(DataValidationError, match="step"):
        derive_declared_output(
            contract, {**norm, "output_column": "step"}, refs, full_descs, baseline_resolution="1h"
        )
    with pytest.raises(DataValidationError, match="单位"):
        derive_declared_output(
            contract, {**norm, "output_unit": "not_a_unit"}, refs, full_descs, baseline_resolution="1h"
        )
    with pytest.raises(DataValidationError, match="至少需提供 1 条"):
        derive_declared_output(contract, norm, [], full_descs, baseline_resolution="1h")


def test_validate_equal_length_inputs_and_formula_expression_and_nested_schema():
    import json
    from pathlib import Path

    from jsonschema import Draft202012Validator

    from iesplan.dataset.contracts import DataValidationError
    from iesplan.dataset.dag import (
        DatasetColumnDescriptor,
        validate_equal_length_inputs,
        validate_formula_expression,
        validate_generator_parameter_semantics,
    )

    eq_rule = {"inputs_field": "inputs", "source_field": "source"}
    formula_rule = {
        "inputs_field": "inputs",
        "alias_field": "alias",
        "source_field": "source",
    }
    schema = {
        "equal_length_inputs": eq_rule,
        "properties": {
            "expression": {"type": "string", "formula_expression": formula_rule},
        },
    }
    descs = {
        1: DatasetColumnDescriptor(1, "ies.device-data", "data_raw", "1h", {"a": "kW"}, row_count=24),
        2: DatasetColumnDescriptor(2, "ies.device-data", "data_raw", "1h", {"b": "kW"}, row_count=24),
        3: DatasetColumnDescriptor(3, "ies.device-data", "data_full", "1h", {"c": "kW"}, row_count=8760),
        4: DatasetColumnDescriptor(4, "ies.device-data", "data_full", "1h", {"d": "kW"}, row_count=8760),
        5: DatasetColumnDescriptor(5, "ies.device-data", "data_raw", "30min", {"e": "kW"}, row_count=24),
    }

    # Equal-length data_raw and data_full both pass
    valid_raw_params = {
        "inputs": [
            {"alias": "load", "source": {"dataset_id": 1, "column": "a"}},
            {"alias": "pv", "source": {"dataset_id": 2, "column": "b"}},
        ],
        "expression": (
            "max(load - pv, 0) + if_else("
            "0 <= hour_of_day < 12 and not (month == 1), "
            "clip(load, 0, 50), round(pv, 2))"
        ),
    }
    validate_generator_parameter_semantics(
        schema, valid_raw_params, baseline_resolution="1h", target_descs=descs
    )
    validate_equal_length_inputs(
        {
            "inputs": [
                {"alias": "c", "source": {"dataset_id": 3, "column": "c"}},
                {"alias": "d", "source": {"dataset_id": 4, "column": "d"}},
            ]
        },
        rule=eq_rule,
        baseline_resolution="1h",
        target_descs=descs,
    )

    # Mixed-length rejection (24 vs 8760)
    with pytest.raises(DataValidationError, match="长度不一致"):
        validate_equal_length_inputs(
            {
                "inputs": [
                    {"alias": "a", "source": {"dataset_id": 1, "column": "a"}},
                    {"alias": "c", "source": {"dataset_id": 3, "column": "c"}},
                ]
            },
            rule=eq_rule,
            baseline_resolution="1h",
            target_descs=descs,
        )

    # Resolution mismatch rejection
    with pytest.raises(DataValidationError, match="分辨率"):
        validate_equal_length_inputs(
            {
                "inputs": [
                    {"alias": "a", "source": {"dataset_id": 1, "column": "a"}},
                    {"alias": "e", "source": {"dataset_id": 5, "column": "e"}},
                ]
            },
            rule=eq_rule,
            baseline_resolution="1h",
            target_descs=descs,
        )

    # Valid Python ternary & calendar builtins
    validate_formula_expression(
        {
            "inputs": [{"alias": "x1", "source": {"dataset_id": 1, "column": "a"}}],
            "expression": "x1 * 2 if day_of_year > 100 or year >= 2025 else step + 1",
        },
        field="expression",
        rule=formula_rule,
    )

    # Disallowed formulas: unknown var, disallowed func, attribute, subscript, comprehension,
    # keyword arg, starred arg, string/bool constant, arity errors, bare function name
    bad_exprs = [
        ("unknown_var + 1", "未声明"),
        ("__import__('os')", "未允许的函数"),
        ("eval('1')", "未允许的函数"),
        ("load.__class__", "语法元素"),
        ("load[0]", "语法元素"),
        ("[x for x in load]", "语法元素"),
        ("round(load, ndigits=2)", "关键字参数"),
        ("max(*load)", "星号展开"),
        ("load + True", "有限数值常量"),
        ("abs(load, pv)", "参数数量"),
        ("clip(load, 0)", "参数数量"),
        ("if_else(load > 0, load)", "参数数量"),
        ("max(load)", "参数数量"),
        ("max + 1", "调用形式"),
        ("load // 2", "二元运算符"),
    ]
    for expr, match in bad_exprs:
        with pytest.raises(DataValidationError, match=match):
            validate_formula_expression(
                {**valid_raw_params, "expression": expr},
                field="expression",
                rule=formula_rule,
            )

    # Duplicate, keyword, shadowed, and malformed aliases rejected
    bad_inputs = [
        ([{"alias": "x1"}, {"alias": "x1"}], "重复"),
        ([{"alias": "for"}], "保留关键字"),
        ([{"alias": "True"}], "保留关键字"),
        ([{"alias": "hour_of_day"}], "内置变量或函数"),
        ([{"alias": "max"}], "内置变量或函数"),
        ([{"alias": "1bad"}], "非法"),
    ]
    for inputs, match in bad_inputs:
        with pytest.raises(DataValidationError, match=match):
            validate_formula_expression(
                {"inputs": inputs, "expression": "step"},
                field="expression",
                rule=formula_rule,
            )

    # plugin-1.0.0.schema.json rejects misplaced/nested formula_expression & equal_length_inputs
    repo_root = Path(__file__).resolve().parents[2]
    plugin_schema = json.loads(
        (repo_root / "contracts/schemas/plugin-1.0.0.schema.json").read_text(encoding="utf-8")
    )
    validator = Draft202012Validator(plugin_schema)
    base_manifest = {
        "schema": "ies.algorithm-plugin",
        "schema_version": "1.0.0",
        "plugin_id": "acme.data_generator.test_formula",
        "version": "1.0.0",
        "kind": "data_generator",
        "name": {"zh_cn": "测试", "en_us": "Test"},
        "description": "Test",
        "license": "MPL-2.0",
        "compatibility": {"pies": ">=2.0.0,<3.0.0"},
        "consumes": ["ies.data-generator-input@1.0.0"],
        "produces": ["ies.device-data@1.0.0"],
        "output_contract": {
            "schema": "ies.device-data",
            "source_mode": {"from_references": "inputs"},
            "kind": "fixed_columns",
            "columns": [{"name": {"from_param": "out_col"}, "unit": "kW"}],
        },
        "runtime": {"entrypoint": ["python3", "generate.py"]},
        "parameters_schema": {
            "type": "object",
            "equal_length_inputs": {"inputs_field": "inputs", "source_field": "source"},
            "properties": {
                "expression": {
                    "type": "string",
                    "formula_expression": {
                        "inputs_field": "inputs",
                        "alias_field": "alias",
                        "source_field": "source",
                    },
                }
            },
        },
        "resources": {
            "default": {"cpu": 1, "memory_mb": 256, "timeout_seconds": 60, "process_limit": 8},
            "maximum": {"cpu": 2, "memory_mb": 512, "timeout_seconds": 120, "process_limit": 16},
        },
        "extensions": {},
    }
    assert validator.is_valid(base_manifest)

    for bad_params_schema in (
        # formula_expression on root is forbidden
        {
            "type": "object",
            "formula_expression": {
                "inputs_field": "inputs",
                "alias_field": "alias",
                "source_field": "source",
            },
        },
        # equal_length_inputs on top-level property is forbidden
        {
            "type": "object",
            "properties": {
                "inputs": {
                    "type": "array",
                    "equal_length_inputs": {"inputs_field": "inputs", "source_field": "source"},
                }
            },
        },
        # Nested formula_expression inside items is forbidden
        {
            "type": "object",
            "properties": {
                "nested": {
                    "type": "array",
                    "items": {
                        "type": "string",
                        "formula_expression": {
                            "inputs_field": "inputs",
                            "alias_field": "alias",
                            "source_field": "source",
                        },
                    },
                }
            },
        },
        # Nested equal_length_inputs inside oneOf is forbidden
        {
            "type": "object",
            "properties": {
                "nested": {
                    "oneOf": [
                        {
                            "type": "object",
                            "equal_length_inputs": {"inputs_field": "inputs", "source_field": "source"},
                        }
                    ]
                }
            },
        },
    ):
        assert not validator.is_valid({**base_manifest, "parameters_schema": bad_params_schema})
