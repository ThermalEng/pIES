"""Canonical runtime output contract validators for engineering solutions and evaluator outputs."""

from __future__ import annotations

import math
from array import array
from collections.abc import Callable, Mapping
from typing import Any, NoReturn

from iesplan.computation.protocols import MATH_STATUSES, check_provider_ref

ENGINEERING_SOLUTION_SCHEMA = "ies.engineering-solution"
ENGINEERING_SOLUTION_VERSION = "1.0.0"

FINANCIAL_EVALUATION_SCHEMA = "ies.financial-evaluation"
FINANCIAL_EVALUATION_VERSION = "1.0.0"

EVALUATION_REPORT_SCHEMA = "ies.evaluation-report"
EVALUATION_REPORT_VERSION = "1.0.0"

_SOLVER_TERMINATION_REASONS = frozenset(
    ("optimal", "time_limit", "infeasible", "unbounded", "not_solved")
)
_FEASIBLE_MATH_STATUSES = frozenset(("solved", "feasible"))
_CONSTRUCTION_UNIT_MODES = frozenset(("mandatory", "optional", "excluded"))

_ENG_REQUIRED_KEYS = ("schema", "schema_version", "solver_summary")
_SOLVER_SUMMARY_REQUIRED_KEYS = (
    "termination_reason",
    "math_status",
    "has_feasible_solution",
    "objective_value",
    "objective_unit",
    "best_bound",
    "relative_gap",
)
_REPORT_REQUIRED_KEYS = (
    "schema",
    "schema_version",
    "title",
    "evaluator",
    "metrics",
    "charts",
    "tables",
)


def _default_raise(message: str) -> NoReturn:
    raise ValueError(message)


_LOCALIZED_TEXT_KEYS = frozenset(("zh-CN", "en-US"))


def _require_localized_text(
    value: object, label: str, fail: Callable[[str], NoReturn]
) -> Mapping[str, str]:
    if not isinstance(value, Mapping):
        fail(f"{label} 须为包含 zh-CN/en-US 的本地化文本对象")
    if not value:
        fail(f"{label} 至少须包含 zh-CN 或 en-US 之一")
    unknown = set(value) - _LOCALIZED_TEXT_KEYS
    if unknown:
        fail(f"{label} 含非法语言键: {sorted(unknown)!r}")
    for lang_key, text in value.items():
        if not isinstance(text, str) or not text:
            fail(f"{label}.{lang_key} 须为非空字符串")
    return value


def _require_display_text(
    value: object, label: str, fail: Callable[[str], NoReturn]
) -> str | Mapping[str, str]:
    if isinstance(value, str):
        if not value:
            fail(f"{label} 须为非空字符串")
        return value
    if isinstance(value, Mapping):
        return _require_localized_text(value, label, fail)
    fail(f"{label} 须为非空字符串或本地化文本对象")


def _require_str(value: object, label: str, fail: Callable[[str], NoReturn]) -> str:
    if not isinstance(value, str) or not value:
        fail(f"{label} 须为非空字符串")
    return value


def _require_opt_str(value: object, label: str, fail: Callable[[str], NoReturn]) -> str | None:
    if value is None:
        return None
    return _require_str(value, label, fail)


def _require_finite_num(value: object, label: str, fail: Callable[[str], NoReturn]) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        fail(f"{label} 须为有限数字，得到 {value!r}")
    num = float(value)
    if not math.isfinite(num):
        fail(f"{label} 禁止 NaN/Inf")
    return num


def _require_opt_finite_num(
    value: object, label: str, fail: Callable[[str], NoReturn]
) -> float | None:
    if value is None:
        return None
    return _require_finite_num(value, label, fail)


def _require_amount_or_num(
    value: object, label: str, fail: Callable[[str], NoReturn], *, allow_none: bool = False
) -> str | float | None:
    if value is None and allow_none:
        return None
    if isinstance(value, str) and value:
        return value
    if not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(float(value)):
        return float(value)
    fail(f"{label} 须为非空字符串或有限数字，得到 {value!r}")


def _require_list(value: object, label: str, fail: Callable[[str], NoReturn]) -> list[Any]:
    if not isinstance(value, list):
        fail(f"{label} 须为列表")
    return value


def _require_int(value: object, label: str, fail: Callable[[str], NoReturn]) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        fail(f"{label} 须为整数，得到 {value!r}")
    return value


def _require_mapping(
    value: object, label: str, fail: Callable[[str], NoReturn]
) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        fail(f"{label} 须为 JSON 对象")
    return value


def _validate_scale_entry(entry: Any, label: str, fail: Callable[[str], NoReturn]) -> None:
    if not isinstance(entry, Mapping):
        fail(f"{label} 须为 JSON 对象")
    _require_keys(entry, ("planning_variable_id", "value", "unit"), label, fail)
    _require_str(entry["planning_variable_id"], f"{label}.planning_variable_id", fail)
    _require_finite_num(entry["value"], f"{label}.value", fail)
    _require_str(entry["unit"], f"{label}.unit", fail)


def _validate_numeric_series(values: Any, label: str, fail: Callable[[str], NoReturn]) -> None:
    if not isinstance(values, (list, array)):
        fail(f"{label} 须为数组")
    if not values:
        fail(f"{label} 不能为空数组")
    for idx, item in enumerate(values):
        _require_finite_num(item, f"{label}[{idx}]", fail)


def _require_keys(
    data: Mapping[str, Any],
    required: tuple[str, ...],
    label: str,
    fail: Callable[[str], NoReturn],
) -> None:
    missing = [k for k in required if k not in data]
    if missing:
        fail(f"{label} 缺少必填字段: {missing!r}")


def _validate_solver_summary(
    summary: Any, fail: Callable[[str], NoReturn]
) -> tuple[str, bool]:
    if not isinstance(summary, Mapping):
        fail("solution.json 缺少 solver_summary 对象")
    _require_keys(summary, _SOLVER_SUMMARY_REQUIRED_KEYS, "solver_summary", fail)

    term = summary["termination_reason"]
    if term not in _SOLVER_TERMINATION_REASONS:
        fail(f"solver_summary.termination_reason 非法: {term!r}")
    math_status = summary["math_status"]
    if math_status not in MATH_STATUSES:
        fail(f"solver_summary.math_status 非法: {math_status!r}")
    has_feasible = summary["has_feasible_solution"]
    if not isinstance(has_feasible, bool):
        fail("solver_summary.has_feasible_solution 须为布尔值")

    obj = _require_opt_finite_num(summary["objective_value"], "solver_summary.objective_value", fail)
    _require_opt_finite_num(summary["best_bound"], "solver_summary.best_bound", fail)
    _require_opt_finite_num(summary["relative_gap"], "solver_summary.relative_gap", fail)
    obj_unit = summary["objective_unit"]
    if obj_unit is not None:
        _require_str(obj_unit, "solver_summary.objective_unit", fail)

    if has_feasible:
        if math_status not in _FEASIBLE_MATH_STATUSES:
            fail(
                "solver_summary.has_feasible_solution=true 要求 math_status 为 solved/feasible, "
                f"实际为 {math_status!r}"
            )
        if obj is None or obj_unit is None:
            fail("solver_summary.has_feasible_solution=true 要求非空 objective_value 与 objective_unit")
    elif math_status in _FEASIBLE_MATH_STATUSES:
        fail(f"solver_summary.has_feasible_solution=false 禁止 math_status={math_status!r}")

    diag = summary.get("solver_diagnostics")
    if diag is not None and not isinstance(diag, Mapping):
        fail("solver_summary.solver_diagnostics 须为 JSON 对象")
    return str(math_status), has_feasible


def validate_engineering_solution_doc(
    data: Any,
    *,
    on_error: Callable[[str], NoReturn] | None = None,
) -> Mapping[str, Any]:
    """Validate canonical ``ies.engineering-solution@1.0.0`` top-level structure & dual-state invariants."""
    fail = on_error or _default_raise
    if not isinstance(data, Mapping):
        fail("solution.json 须为 JSON 对象")
    _require_keys(data, _ENG_REQUIRED_KEYS, "solution.json", fail)
    if (
        data["schema"] != ENGINEERING_SOLUTION_SCHEMA
        or data["schema_version"] != ENGINEERING_SOLUTION_VERSION
    ):
        fail(f"solution.json schema 非法: {data.get('schema')!r}@{data.get('schema_version')!r}")

    _math_status, has_feasible = _validate_solver_summary(data["solver_summary"], fail)

    raw_units = data.get("construction_units")
    if raw_units is not None:
        units = _require_list(raw_units, "solution.construction_units", fail)
        for idx, unit in enumerate(units):
            if not isinstance(unit, Mapping):
                fail(f"construction_units[{idx}] 须为 JSON 对象")
            _require_keys(
                unit,
                ("unit_id", "instance_id", "mode", "built", "scales"),
                f"construction_units[{idx}]",
                fail,
            )
            _require_str(unit["unit_id"], f"construction_units[{idx}].unit_id", fail)
            _require_str(unit["instance_id"], f"construction_units[{idx}].instance_id", fail)
            if unit["mode"] not in _CONSTRUCTION_UNIT_MODES:
                fail(f"construction_units[{idx}].mode 非法: {unit['mode']!r}")
            if not isinstance(unit["built"], bool):
                fail(f"construction_units[{idx}].built 须为布尔值")
            raw_scales = _require_list(unit["scales"], f"construction_units[{idx}].scales", fail)
            for s_idx, scale in enumerate(raw_scales):
                _validate_scale_entry(scale, f"construction_units[{idx}].scales[{s_idx}]", fail)

    raw_series = data.get("series")
    if raw_series is not None:
        if not isinstance(raw_series, Mapping):
            fail("solution.series 须为 JSON 对象或 null")
        for sid, entry in raw_series.items():
            _require_str(sid, "solution.series key", fail)
            if not isinstance(entry, Mapping):
                fail(f"solution.series[{sid!r}] 须为 JSON 对象")
            _require_keys(
                entry,
                ("instance_id", "variable_id", "unit", "values"),
                f"solution.series[{sid!r}]",
                fail,
            )
            _require_str(entry["instance_id"], f"solution.series[{sid!r}].instance_id", fail)
            _require_str(entry["variable_id"], f"solution.series[{sid!r}].variable_id", fail)
            _require_str(entry["unit"], f"solution.series[{sid!r}].unit", fail)
            _validate_numeric_series(entry["values"], f"solution.series[{sid!r}].values", fail)

    raw_sys = data.get("system_series")
    if raw_sys is not None:
        if not isinstance(raw_sys, Mapping):
            fail("solution.system_series 须为 JSON 对象或 null")
        for sid, entry in raw_sys.items():
            _require_str(sid, "solution.system_series key", fail)
            if not isinstance(entry, Mapping):
                fail(f"solution.system_series[{sid!r}] 须为 JSON 对象")
            _require_keys(
                entry,
                ("block", "variable", "unit", "values"),
                f"solution.system_series[{sid!r}]",
                fail,
            )
            _require_str(entry["block"], f"solution.system_series[{sid!r}].block", fail)
            _require_str(entry["variable"], f"solution.system_series[{sid!r}].variable", fail)
            _require_str(entry["unit"], f"solution.system_series[{sid!r}].unit", fail)
            _validate_numeric_series(entry["values"], f"solution.system_series[{sid!r}].values", fail)

    raw_pvars = data.get("planning_variables")
    if raw_pvars is not None:
        for idx, entry in enumerate(_require_list(raw_pvars, "solution.planning_variables", fail)):
            _validate_scale_entry(entry, f"solution.planning_variables[{idx}]", fail)

    if has_feasible:
        if raw_units is None or raw_series is None or raw_sys is None:
            fail("有可行解时 solution.json 须同时提供 construction_units, series 与 system_series")
    else:
        if raw_units or raw_series or raw_sys or raw_pvars:
            fail(
                "无可行解时 solution.json 禁止包含非空 "
                "construction_units/series/system_series/planning_variables"
            )

    for opt_map in ("metrics", "model_sources", "extensions"):
        val = data.get(opt_map)
        if val is not None and not isinstance(val, Mapping):
            fail(f"solution.{opt_map} 须为 JSON 对象")

    return data


def validate_evaluation_report_doc(
    data: Any,
    *,
    expected_evaluator: str | None = None,
) -> dict[str, Any]:
    """Validate canonical ``ies.evaluation-report@1.0.0`` top-level structure & required fields."""
    fail = _default_raise
    if not isinstance(data, Mapping):
        fail("evaluation_report.json 须为 JSON 对象")
    _require_keys(data, _REPORT_REQUIRED_KEYS, "evaluation_report.json", fail)
    if data["schema"] != EVALUATION_REPORT_SCHEMA or data["schema_version"] != EVALUATION_REPORT_VERSION:
        fail(
            f"evaluation_report.json schema 非法: {data.get('schema')!r}@{data.get('schema_version')!r}"
        )
    _require_display_text(data["title"], "evaluation_report.title", fail)
    evaluator = check_provider_ref(data["evaluator"], "evaluation_report.evaluator")
    if expected_evaluator is not None and evaluator != expected_evaluator:
        fail(f"evaluation_report.json evaluator 不匹配: {evaluator!r} != {expected_evaluator!r}")
    if "summary" in data and data["summary"] is not None:
        if isinstance(data["summary"], Mapping):
            _require_localized_text(data["summary"], "evaluation_report.summary", fail)
        elif not isinstance(data["summary"], str):
            fail("evaluation_report.summary 须为字符串、本地化文本对象或 null")
    if "extensions" in data and not isinstance(data["extensions"], Mapping):
        fail("evaluation_report.extensions 须为 JSON 对象")

    for idx, metric in enumerate(_require_list(data["metrics"], "evaluation_report.metrics", fail)):
        m_label = f"evaluation_report.metrics[{idx}]"
        if not isinstance(metric, Mapping):
            fail(f"{m_label} 须为 JSON 对象")
        _require_keys(metric, ("id", "label", "value", "unit"), m_label, fail)
        _require_str(metric["id"], f"{m_label}.id", fail)
        _require_display_text(metric["label"], f"{m_label}.label", fail)
        _require_str(metric["unit"], f"{m_label}.unit", fail)
        _require_amount_or_num(metric["value"], f"{m_label}.value", fail, allow_none=True)

    for idx, chart in enumerate(_require_list(data["charts"], "evaluation_report.charts", fail)):
        c_label = f"evaluation_report.charts[{idx}]"
        if not isinstance(chart, Mapping):
            fail(f"{c_label} 须为 JSON 对象")
        _require_keys(
            chart,
            ("id", "title", "x_label", "y_label", "y_unit", "series"),
            c_label,
            fail,
        )
        _require_str(chart["id"], f"{c_label}.id", fail)
        _require_display_text(chart["title"], f"{c_label}.title", fail)
        _require_display_text(chart["x_label"], f"{c_label}.x_label", fail)
        _require_display_text(chart["y_label"], f"{c_label}.y_label", fail)
        _require_str(chart["y_unit"], f"{c_label}.y_unit", fail)
        if "x_unit" in chart:
            _require_opt_str(chart["x_unit"], f"{c_label}.x_unit", fail)
        if "chart_type" in chart and chart["chart_type"] not in (
            "line",
            "bar",
            "area",
            "scatter",
            "tornado",
            "heatmap",
        ):
            fail(f"{c_label}.chart_type 非法: {chart['chart_type']!r}")
        if "x_values" in chart:
            x_vals = _require_list(chart["x_values"], f"{c_label}.x_values", fail)
            for x_idx, xv in enumerate(x_vals):
                if not isinstance(xv, str):
                    _require_finite_num(xv, f"{c_label}.x_values[{x_idx}]", fail)
        if "y_values" in chart:
            y_vals = _require_list(chart["y_values"], f"{c_label}.y_values", fail)
            for y_idx, yv in enumerate(y_vals):
                if not isinstance(yv, str):
                    _require_finite_num(yv, f"{c_label}.y_values[{y_idx}]", fail)
        if "reference_lines" in chart:
            ref_lines = _require_list(
                chart["reference_lines"], f"{c_label}.reference_lines", fail
            )
            for rl_idx, rl in enumerate(ref_lines):
                rl_label = f"{c_label}.reference_lines[{rl_idx}]"
                rl_map = _require_mapping(rl, rl_label, fail)
                _require_keys(rl_map, ("axis", "value"), rl_label, fail)
                if rl_map["axis"] not in ("x", "y"):
                    fail(f"{rl_label}.axis 非法: {rl_map['axis']!r}")
                if not isinstance(rl_map["value"], str):
                    _require_finite_num(rl_map["value"], f"{rl_label}.value", fail)
                if "label" in rl_map:
                    _require_display_text(rl_map["label"], f"{rl_label}.label", fail)
                if "style" in rl_map and rl_map["style"] not in ("solid", "dashed", "dotted"):
                    fail(f"{rl_label}.style 非法: {rl_map['style']!r}")
        if "baseline_point" in chart:
            bp_label = f"{c_label}.baseline_point"
            bp_map = _require_mapping(chart["baseline_point"], bp_label, fail)
            _require_keys(bp_map, ("x", "y"), bp_label, fail)
            for axis_k in ("x", "y"):
                if not isinstance(bp_map[axis_k], str):
                    _require_finite_num(bp_map[axis_k], f"{bp_label}.{axis_k}", fail)
            if "label" in bp_map:
                _require_display_text(bp_map["label"], f"{bp_label}.label", fail)
        series_list = _require_list(chart["series"], f"{c_label}.series", fail)
        if not series_list:
            fail(f"{c_label}.series 不能为空")
        for s_idx, series_item in enumerate(series_list):
            s_label = f"{c_label}.series[{s_idx}]"
            if not isinstance(series_item, Mapping):
                fail(f"{s_label} 须为 JSON 对象")
            _require_keys(series_item, ("id", "label", "values"), s_label, fail)
            _require_str(series_item["id"], f"{s_label}.id", fail)
            _require_display_text(series_item["label"], f"{s_label}.label", fail)
            if "unit" in series_item:
                _require_opt_str(series_item["unit"], f"{s_label}.unit", fail)
            for v_idx, sv in enumerate(_require_list(series_item["values"], f"{s_label}.values", fail)):
                _require_opt_finite_num(sv, f"{s_label}.values[{v_idx}]", fail)

    for idx, table in enumerate(_require_list(data["tables"], "evaluation_report.tables", fail)):
        t_label = f"evaluation_report.tables[{idx}]"
        if not isinstance(table, Mapping):
            fail(f"{t_label} 须为 JSON 对象")
        _require_keys(table, ("id", "title", "columns", "rows"), t_label, fail)
        _require_str(table["id"], f"{t_label}.id", fail)
        _require_display_text(table["title"], f"{t_label}.title", fail)
        columns = _require_list(table["columns"], f"{t_label}.columns", fail)
        if not columns:
            fail(f"{t_label}.columns 不能为空")
        for col_idx, col in enumerate(columns):
            col_label = f"{t_label}.columns[{col_idx}]"
            if not isinstance(col, Mapping):
                fail(f"{col_label} 须为 JSON 对象")
            _require_keys(col, ("id", "label"), col_label, fail)
            _require_str(col["id"], f"{col_label}.id", fail)
            _require_display_text(col["label"], f"{col_label}.label", fail)
            if "unit" in col:
                _require_opt_str(col["unit"], f"{col_label}.unit", fail)
        rows = _require_list(table["rows"], f"{t_label}.rows", fail)
        for r_idx, row in enumerate(rows):
            r_cells = _require_list(row, f"{t_label}.rows[{r_idx}]", fail)
            for c_idx, cell in enumerate(r_cells):
                if cell is None or isinstance(cell, (str, bool, int)):
                    continue
                if isinstance(cell, float) and math.isfinite(cell):
                    continue
                if isinstance(cell, Mapping):
                    _require_localized_text(cell, f"{t_label}.rows[{r_idx}][{c_idx}]", fail)
                    continue
                fail(f"{t_label}.rows[{r_idx}][{c_idx}] 须为有效标量或本地化文本对象")

    return dict(data)


_FIN_EVAL_STR_FIELDS = (
    "status",
    "perspective",
    "currency",
    "price_basis",
    "construction_total",
    "construction_total_unit",
    "annual_fixed_om",
)
_FIN_EVAL_INT_MINS = (
    ("evaluation_years", 1),
    ("operation_years", 1),
    ("construction_period", 0),
    ("base_year", 1),
)
_FIN_EVAL_LIST_FIELDS = (
    "construction_units",
    "payments_applied",
    "salvage_recoveries",
    "net_cashflows",
    "cost_items",
    "amounts",
    "cash_movements",
    "assets",
    "annual_operation",
    "monthly_demand",
    "monthly_tiered_bills",
    "annual_net_flows",
)
_FIN_EVAL_TAX_LIST_FIELDS = (
    "vat",
    "vat_categories",
    "refunds",
    "income",
    "depreciation",
    "loss_balances",
    "derived",
)

_COST_ITEM_COMPONENTS = frozenset(
    ("construction", "maintenance", "energy_purchase", "energy_sale", "max_capacity")
)
_SALVAGE_COMPONENTS = frozenset(("construction", "maintenance", "composite_asset"))


_FIN_LIST_SPECS: dict[str, tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]] = {
    "net_cashflows": (("id", "direction"), ("t",), ("amount",)),
    "payments_applied": ((), ("t",), ("ratio", "amount")),
    "annual_operation": (
        (),
        ("financial_year",),
        ("energy_net", "variable_om", "fixed_om", "maintenance", "demand_charge", "net"),
    ),
}
_FIN_TAX_LIST_SPECS: dict[str, tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]] = {
    "vat": (
        ("pool",),
        ("month",),
        (
            "output_tax",
            "deductible_input",
            "paid",
            "refund_claimed",
            "refund_arrived",
            "carry",
            "receivable",
        ),
    ),
    "vat_categories": (
        ("tax_category", "pool"),
        ("month",),
        ("output_tax", "deductible_input"),
    ),
    "refunds": (("pool",), ("period", "arrival_period"), ("amount",)),
    "income": (
        (),
        ("year",),
        ("taxable_base", "loss_used", "loss_generated", "loss_expired", "assessed"),
    ),
    "loss_balances": (("vintage_id",), ("year", "last_usable_year"), ("amount",)),
    "derived": (("surtax_id", "axis"), ("period", "payment_period"), ("assessed", "paid")),
}


def _validate_fin_spec_row(
    obj: Mapping[str, Any],
    spec: tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]],
    label: str,
    fail: Callable[[str], NoReturn],
) -> None:
    str_keys, int_keys, num_keys = spec
    _require_keys(obj, str_keys + int_keys + num_keys, label, fail)
    for k in str_keys:
        _require_str(obj[k], f"{label}.{k}", fail)
    for k in int_keys:
        if k == "last_usable_year" and obj[k] is None:
            continue
        _require_int(obj[k], f"{label}.{k}", fail)
    for k in num_keys:
        _require_amount_or_num(obj[k], f"{label}.{k}", fail)


def _validate_fin_time_point(at: Any, label: str, fail: Callable[[str], NoReturn]) -> None:
    at_map = _require_mapping(at, label, fail)
    kind = _require_str(at_map.get("kind"), f"{label}.kind", fail)
    p_key = "year" if kind == "financial_year" else "month"
    if p_key not in at_map:
        fail(f"{label} 缺少必填字段: {[p_key]!r}")
    _require_int(at_map[p_key], f"{label}.{p_key}", fail)


def _validate_fin_construction_unit(
    item: Mapping[str, Any], label: str, fail: Callable[[str], NoReturn]
) -> None:
    _require_keys(item, ("unit_id", "instance_id", "mode", "built", "scales"), label, fail)
    for k in ("unit_id", "instance_id", "mode"):
        _require_str(item[k], f"{label}.{k}", fail)
    if not isinstance(item["built"], bool):
        fail(f"{label}.built 须为布尔值")
    for s_idx, scale in enumerate(_require_list(item["scales"], f"{label}.scales", fail)):
        s_label = f"{label}.scales[{s_idx}]"
        s_map = _require_mapping(scale, s_label, fail)
        _require_keys(s_map, ("planning_variable_id", "value", "unit"), s_label, fail)
        _require_str(s_map["planning_variable_id"], f"{s_label}.planning_variable_id", fail)
        _require_amount_or_num(s_map["value"], f"{s_label}.value", fail)
        _require_str(s_map["unit"], f"{s_label}.unit", fail)


def _validate_fin_cost_item(
    item: Mapping[str, Any], label: str, fail: Callable[[str], NoReturn]
) -> None:
    _require_keys(
        item,
        (
            "instance_id",
            "component",
            "item_id",
            "interface_id",
            "tax_category",
            "axis",
            "period",
            "raw",
            "gross",
            "deductible_input",
            "output_tax",
            "net_basis",
            "net_revenue",
            "unit",
        ),
        label,
        fail,
    )
    for k in ("instance_id", "tax_category", "axis", "unit"):
        _require_str(item[k], f"{label}.{k}", fail)
    comp = _require_str(item["component"], f"{label}.component", fail)
    if comp not in _COST_ITEM_COMPONENTS:
        fail(f"{label}.component 须为 {sorted(_COST_ITEM_COMPONENTS)} 之一，得到 {comp!r}")
    if comp in ("construction", "maintenance"):
        _require_str(item["item_id"], f"{label}.item_id", fail)
        if item["interface_id"] is not None:
            fail(f"{label}.interface_id 对于 {comp} 须为 null")
    else:
        if item["item_id"] is not None:
            fail(f"{label}.item_id 对于 {comp} 须为 null")
        _require_str(item["interface_id"], f"{label}.interface_id", fail)
    _require_int(item["period"], f"{label}.period", fail)
    for k in ("raw", "gross", "deductible_input", "output_tax", "net_basis", "net_revenue"):
        _require_amount_or_num(item[k], f"{label}.{k}", fail)


def _validate_fin_salvage_recovery(
    item: Mapping[str, Any], label: str, fail: Callable[[str], NoReturn]
) -> None:
    _require_keys(item, ("asset_id", "instance_id", "component", "item_id", "t", "amount"), label, fail)
    _require_str(item["asset_id"], f"{label}.asset_id", fail)
    comp = _require_str(item["component"], f"{label}.component", fail)
    if comp not in _SALVAGE_COMPONENTS:
        fail(f"{label}.component 须为 {sorted(_SALVAGE_COMPONENTS)} 之一，得到 {comp!r}")
    if comp == "composite_asset":
        if item["instance_id"] is not None or item["item_id"] is not None:
            fail(f"{label} 全局组合资产的 instance_id 与 item_id 须为 null")
    else:
        _require_str(item["instance_id"], f"{label}.instance_id", fail)
        _require_str(item["item_id"], f"{label}.item_id", fail)
    _require_int(item["t"], f"{label}.t", fail)
    _require_amount_or_num(item["amount"], f"{label}.amount", fail)


def _validate_fin_monthly_demand(
    item: Mapping[str, Any], label: str, fail: Callable[[str], NoReturn]
) -> None:
    _require_keys(
        item,
        (
            "instance_id",
            "interface_id",
            "calendar_year",
            "calendar_month",
            "financial_year",
            "peak_power",
            "peak_unit",
            "rate",
            "charge",
        ),
        label,
        fail,
    )
    for k in ("instance_id", "interface_id", "peak_unit"):
        _require_str(item[k], f"{label}.{k}", fail)
    for k in ("calendar_year", "calendar_month", "financial_year"):
        _require_int(item[k], f"{label}.{k}", fail)
    for k in ("peak_power", "charge"):
        _require_amount_or_num(item[k], f"{label}.{k}", fail)
    rate = _require_mapping(item["rate"], f"{label}.rate", fail)
    _require_keys(rate, ("value", "unit"), f"{label}.rate", fail)
    _require_amount_or_num(rate["value"], f"{label}.rate.value", fail)
    if "peak_step" in item:
        peak_step = _require_int(item["peak_step"], f"{label}.peak_step", fail)
        if peak_step < 0:
            fail(f"{label}.peak_step 须为非负整数: {peak_step!r}")
    if "peak_timestamp" in item:
        _require_opt_str(item["peak_timestamp"], f"{label}.peak_timestamp", fail)
    if "peak_tie_count" in item:
        tie_count = _require_int(item["peak_tie_count"], f"{label}.peak_tie_count", fail)
        if tie_count < 1:
            fail(f"{label}.peak_tie_count 须 >= 1: {tie_count!r}")
    _require_str(rate["unit"], f"{label}.rate.unit", fail)


def _validate_fin_monthly_tiered_bill(
    item: Mapping[str, Any], label: str, fail: Callable[[str], NoReturn]
) -> None:
    _require_keys(
        item,
        (
            "instance_id",
            "interface_id",
            "direction",
            "calendar_year",
            "calendar_month",
            "financial_year",
            "total_quantity",
            "quantity_unit",
            "tiers",
            "total_charge",
        ),
        label,
        fail,
    )
    for k in ("instance_id", "interface_id", "quantity_unit"):
        _require_str(item[k], f"{label}.{k}", fail)
    direction = _require_str(item["direction"], f"{label}.direction", fail)
    if direction not in ("purchase", "sale"):
        fail(f"{label}.direction 须为 'purchase' 或 'sale'，得到 {direction!r}")
    for k in ("calendar_year", "calendar_month", "financial_year"):
        _require_int(item[k], f"{label}.{k}", fail)
    for k in ("total_quantity", "total_charge"):
        _require_amount_or_num(item[k], f"{label}.{k}", fail)
    tiers = _require_list(item["tiers"], f"{label}.tiers", fail)
    for idx, raw_tier in enumerate(tiers):
        t_label = f"{label}.tiers[{idx}]"
        t_map = _require_mapping(raw_tier, t_label, fail)
        _require_keys(t_map, ("tier_index", "quantity", "rate", "charge"), t_label, fail)
        t_idx = _require_int(t_map["tier_index"], f"{t_label}.tier_index", fail)
        if t_idx < 0:
            fail(f"{t_label}.tier_index 须为非负整数")
        _require_amount_or_num(t_map["quantity"], f"{t_label}.quantity", fail)
        _require_amount_or_num(t_map["charge"], f"{t_label}.charge", fail)
        rate = _require_mapping(t_map["rate"], f"{t_label}.rate", fail)
        _require_keys(rate, ("value", "unit"), f"{t_label}.rate", fail)
        _require_amount_or_num(rate["value"], f"{t_label}.rate.value", fail)
        _require_str(rate["unit"], f"{t_label}.rate.unit", fail)


def _validate_fin_amount(
    item: Mapping[str, Any], label: str, fail: Callable[[str], NoReturn]
) -> None:
    _require_keys(item, ("id", "axis", "unit", "values"), label, fail)
    for k in ("id", "axis", "unit"):
        _require_str(item[k], f"{label}.{k}", fail)
    for v_idx, entry in enumerate(_require_list(item["values"], f"{label}.values", fail)):
        v_label = f"{label}.values[{v_idx}]"
        v_map = _require_mapping(entry, v_label, fail)
        _require_keys(v_map, ("period", "value"), v_label, fail)
        _require_int(v_map["period"], f"{v_label}.period", fail)
        _require_amount_or_num(v_map["value"], f"{v_label}.value", fail)


def _validate_fin_cash_movement(
    item: Mapping[str, Any], label: str, fail: Callable[[str], NoReturn]
) -> None:
    str_keys = ("id", "axis", "direction")
    num_keys = (
        "raw",
        "gross",
        "deductible_input",
        "net_basis",
        "output_tax",
        "net_revenue",
        "end_unpaid",
    )
    _require_keys(item, (*str_keys, "period", "tax_category", *num_keys, "payments"), label, fail)
    for k in str_keys:
        _require_str(item[k], f"{label}.{k}", fail)
    _require_opt_str(item["tax_category"], f"{label}.tax_category", fail)
    _require_int(item["period"], f"{label}.period", fail)
    for k in num_keys:
        _require_amount_or_num(item[k], f"{label}.{k}", fail)
    for p_idx, payment in enumerate(_require_list(item["payments"], f"{label}.payments", fail)):
        p_label = f"{label}.payments[{p_idx}]"
        p_map = _require_mapping(payment, p_label, fail)
        _require_keys(p_map, ("at", "ratio", "amount"), p_label, fail)
        _validate_fin_time_point(p_map["at"], f"{p_label}.at", fail)
        _require_amount_or_num(p_map["ratio"], f"{p_label}.ratio", fail)
        _require_amount_or_num(p_map["amount"], f"{p_label}.amount", fail)


def _validate_fin_asset(
    item: Mapping[str, Any], label: str, fail: Callable[[str], NoReturn]
) -> None:
    _require_keys(
        item, ("id", "tax_category", "basis", "capitalized_at", "available_from", "book_values"), label, fail
    )
    _require_str(item["id"], f"{label}.id", fail)
    _require_str(item["tax_category"], f"{label}.tax_category", fail)
    _require_amount_or_num(item["basis"], f"{label}.basis", fail)
    _validate_fin_time_point(item["capitalized_at"], f"{label}.capitalized_at", fail)
    _require_int(item["available_from"], f"{label}.available_from", fail)
    for b_idx, bv in enumerate(_require_list(item["book_values"], f"{label}.book_values", fail)):
        b_label = f"{label}.book_values[{b_idx}]"
        b_map = _require_mapping(bv, b_label, fail)
        _require_keys(b_map, ("year", "value"), b_label, fail)
        _require_int(b_map["year"], f"{b_label}.year", fail)
        _require_amount_or_num(b_map["value"], f"{b_label}.value", fail)


def _validate_fin_depreciation(
    item: Mapping[str, Any], label: str, fail: Callable[[str], NoReturn]
) -> None:
    _require_keys(item, ("tax_category", "base_from", "year", "amount"), label, fail)
    _require_str(item["tax_category"], f"{label}.tax_category", fail)
    _require_str(item["base_from"], f"{label}.base_from", fail)
    _require_int(item["year"], f"{label}.year", fail)
    _require_amount_or_num(item["amount"], f"{label}.amount", fail)


def _validate_fin_comparison(
    comparison: Any, fail: Callable[[str], NoReturn]
) -> None:
    comp = _require_mapping(comparison, "financial_evaluation.comparison", fail)
    mode = _require_str(comp.get("mode"), "financial_evaluation.comparison.mode", fail)
    if mode == "absolute":
        return
    _require_keys(
        comp, ("baseline_source", "comparability", "facts"), "financial_evaluation.comparison", fail
    )
    bs = _require_mapping(comp["baseline_source"], "financial_evaluation.comparison.baseline_source", fail)
    _require_str(bs.get("kind"), "financial_evaluation.comparison.baseline_source.kind", fail)
    _require_mapping(comp["comparability"], "financial_evaluation.comparison.comparability", fail)
    facts = _require_mapping(comp["facts"], "financial_evaluation.comparison.facts", fail)
    for alias, fact in facts.items():
        f_label = f"financial_evaluation.comparison.facts[{alias!r}]"
        f_map = _require_mapping(fact, f_label, fail)
        _require_keys(f_map, ("axis", "unit", "values"), f_label, fail)
        _require_str(f_map["axis"], f"{f_label}.axis", fail)
        _require_str(f_map["unit"], f"{f_label}.unit", fail)
        for v_idx, val in enumerate(_require_list(f_map["values"], f"{f_label}.values", fail)):
            _require_amount_or_num(val, f"{f_label}.values[{v_idx}]", fail)
    if mode == "difference":
        _require_keys(
            comp,
            ("baseline_net_flows", "evaluation_net_flows"),
            "financial_evaluation.comparison",
            fail,
        )
        base_flows = _require_list(
            comp["baseline_net_flows"], "financial_evaluation.comparison.baseline_net_flows", fail
        )
        eval_flows = _require_list(
            comp["evaluation_net_flows"], "financial_evaluation.comparison.evaluation_net_flows", fail
        )
        for idx, val in enumerate(base_flows):
            _require_amount_or_num(val, f"financial_evaluation.comparison.baseline_net_flows[{idx}]", fail)
        for idx, val in enumerate(eval_flows):
            _require_amount_or_num(val, f"financial_evaluation.comparison.evaluation_net_flows[{idx}]", fail)
        if len(base_flows) != len(eval_flows):
            fail("financial_evaluation.comparison baseline_net_flows 与 evaluation_net_flows 长度须一致")


def _validate_fin_list_item(
    key: str, item: Any, idx: int, fail: Callable[[str], NoReturn]
) -> None:
    label = f"financial_evaluation.{key}[{idx}]"
    obj = _require_mapping(item, label, fail)
    if key in _FIN_LIST_SPECS:
        _validate_fin_spec_row(obj, _FIN_LIST_SPECS[key], label, fail)
    elif key == "cost_items":
        _validate_fin_cost_item(obj, label, fail)
    elif key == "salvage_recoveries":
        _validate_fin_salvage_recovery(obj, label, fail)
    elif key == "construction_units":
        _validate_fin_construction_unit(obj, label, fail)
    elif key == "monthly_demand":
        _validate_fin_monthly_demand(obj, label, fail)
    elif key == "monthly_tiered_bills":
        _validate_fin_monthly_tiered_bill(obj, label, fail)
    elif key == "amounts":
        _validate_fin_amount(obj, label, fail)
    elif key == "cash_movements":
        _validate_fin_cash_movement(obj, label, fail)
    elif key == "assets":
        _validate_fin_asset(obj, label, fail)


def validate_financial_evaluation_doc(data: Any) -> dict[str, Any]:
    """Validate canonical ``ies.financial-evaluation@1.0.0`` structure & required fields."""
    fail = _default_raise
    if not isinstance(data, Mapping):
        fail("financial_evaluation.json 须为 JSON 对象")
    if data.get("schema") != FINANCIAL_EVALUATION_SCHEMA:
        fail(f"financial_evaluation.json schema 非法: {data.get('schema')!r}")
    if data.get("schema_version") != FINANCIAL_EVALUATION_VERSION:
        fail(f"financial_evaluation.json schema_version 非法: {data.get('schema_version')!r}")

    for key in _FIN_EVAL_STR_FIELDS:
        _require_str(data.get(key), f"financial_evaluation.{key}", fail)
    if "perspective_description" in data:
        _require_opt_str(
            data["perspective_description"], "financial_evaluation.perspective_description", fail
        )
    if not isinstance(data.get("profile_id"), str):
        fail("financial_evaluation.profile_id 须为字符串")
    for key, minimum in _FIN_EVAL_INT_MINS:
        val = _require_int(data.get(key), f"financial_evaluation.{key}", fail)
        if val < minimum:
            fail(f"financial_evaluation.{key} 须为 >= {minimum} 的整数，得到 {val!r}")
    discount_rate = data.get("discount_rate")
    if (
        isinstance(discount_rate, bool)
        or not isinstance(discount_rate, (int, float))
        or not math.isfinite(float(discount_rate))
    ):
        fail(f"financial_evaluation.discount_rate 须为有限数值，得到 {discount_rate!r}")
    for key in _FIN_EVAL_LIST_FIELDS:
        items = _require_list(data.get(key), f"financial_evaluation.{key}", fail)
        if key == "annual_net_flows":
            for idx, item in enumerate(items):
                _require_amount_or_num(item, f"financial_evaluation.annual_net_flows[{idx}]", fail)
        else:
            for idx, item in enumerate(items):
                _validate_fin_list_item(key, item, idx, fail)

    _validate_fin_comparison(data.get("comparison"), fail)

    tax_cash = _require_mapping(data.get("tax_cash"), "financial_evaluation.tax_cash", fail)
    for key in _FIN_EVAL_TAX_LIST_FIELDS:
        subitems = _require_list(tax_cash.get(key), f"financial_evaluation.tax_cash.{key}", fail)
        for idx, item in enumerate(subitems):
            t_label = f"financial_evaluation.tax_cash.{key}[{idx}]"
            t_map = _require_mapping(item, t_label, fail)
            if key == "depreciation":
                _validate_fin_depreciation(t_map, t_label, fail)
            else:
                if key == "income" and "tax" in t_map:
                    fail(f"{t_label}.tax 已退役，请仅使用 assessed")
                _validate_fin_spec_row(t_map, _FIN_TAX_LIST_SPECS[key], t_label, fail)

    evaluation = _require_mapping(data.get("evaluation"), "financial_evaluation.evaluation", fail)
    _require_keys(
        evaluation,
        (
            "rows",
            "npv",
            "npv_unit",
            "irr",
            "irr_status",
            "static_payback",
            "static_status",
            "dynamic_payback",
            "dynamic_status",
        ),
        "financial_evaluation.evaluation",
        fail,
    )
    ev_rows = _require_list(evaluation["rows"], "financial_evaluation.evaluation.rows", fail)
    for idx, row in enumerate(ev_rows):
        r_label = f"financial_evaluation.evaluation.rows[{idx}]"
        row_map = _require_mapping(row, r_label, fail)
        _require_keys(
            row_map, ("year", "net", "discounted", "cumulative", "cumulative_discounted"), r_label, fail
        )
        _require_int(row_map["year"], f"{r_label}.year", fail)
        for col in ("net", "discounted", "cumulative", "cumulative_discounted"):
            _require_amount_or_num(row_map[col], f"{r_label}.{col}", fail)
    _require_amount_or_num(evaluation["npv"], "financial_evaluation.evaluation.npv", fail)
    _require_str(evaluation["npv_unit"], "financial_evaluation.evaluation.npv_unit", fail)
    _require_amount_or_num(
        evaluation["irr"], "financial_evaluation.evaluation.irr", fail, allow_none=True
    )
    _require_str(evaluation["irr_status"], "financial_evaluation.evaluation.irr_status", fail)
    for prefix in ("static", "dynamic"):
        _require_str(
            evaluation[f"{prefix}_status"],
            f"financial_evaluation.evaluation.{prefix}_status",
            fail,
        )
        pb_val = _require_amount_or_num(
            evaluation[f"{prefix}_payback"],
            f"financial_evaluation.evaluation.{prefix}_payback",
            fail,
            allow_none=True,
        )
        if pb_val is not None:
            _require_str(
                evaluation.get(f"{prefix}_payback_unit"),
                f"financial_evaluation.evaluation.{prefix}_payback_unit",
                fail,
            )
    return dict(data)


__all__ = [
    "ENGINEERING_SOLUTION_SCHEMA",
    "ENGINEERING_SOLUTION_VERSION",
    "EVALUATION_REPORT_SCHEMA",
    "EVALUATION_REPORT_VERSION",
    "FINANCIAL_EVALUATION_SCHEMA",
    "FINANCIAL_EVALUATION_VERSION",
    "validate_engineering_solution_doc",
    "validate_evaluation_report_doc",
    "validate_financial_evaluation_doc",
]
