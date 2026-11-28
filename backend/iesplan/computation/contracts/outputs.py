"""Canonical runtime output contract validators for engineering solutions and evaluator outputs."""

from __future__ import annotations

import math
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
_CONSTRUCTION_UNIT_MODES = frozenset(("mandatory", "optional"))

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


def _require_str(value: object, label: str, fail: Callable[[str], NoReturn]) -> str:
    if not isinstance(value, str) or not value:
        fail(f"{label} 须为非空字符串")
    return value


def _require_opt_finite_num(
    value: object, label: str, fail: Callable[[str], NoReturn]
) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        fail(f"{label} 须为有限数字或 null，得到 {value!r}")
    num = float(value)
    if not math.isfinite(num):
        fail(f"{label} 禁止 NaN/Inf")
    return num


def _require_list(value: object, label: str, fail: Callable[[str], NoReturn]) -> list[Any]:
    if not isinstance(value, list):
        fail(f"{label} 须为列表")
    return value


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
            _require_list(unit["scales"], f"construction_units[{idx}].scales", fail)

    raw_series = data.get("series")
    if raw_series is not None:
        if not isinstance(raw_series, Mapping):
            fail("solution.series 须为 JSON 对象或 null")
        for sid, entry in raw_series.items():
            if not isinstance(entry, Mapping):
                fail(f"solution.series[{sid!r}] 须为 JSON 对象")
            _require_keys(
                entry,
                ("instance_id", "variable_id", "unit", "values"),
                f"solution.series[{sid!r}]",
                fail,
            )

    raw_sys = data.get("system_series")
    if raw_sys is not None:
        if not isinstance(raw_sys, Mapping):
            fail("solution.system_series 须为 JSON 对象或 null")
        for sid, entry in raw_sys.items():
            if not isinstance(entry, Mapping):
                fail(f"solution.system_series[{sid!r}] 须为 JSON 对象")
            _require_keys(
                entry,
                ("block", "variable", "unit", "values"),
                f"solution.system_series[{sid!r}]",
                fail,
            )

    raw_pvars = data.get("planning_variables")
    if raw_pvars is not None:
        _require_list(raw_pvars, "solution.planning_variables", fail)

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
    _require_str(data["title"], "evaluation_report.title", fail)
    evaluator = check_provider_ref(data["evaluator"], "evaluation_report.evaluator")
    if expected_evaluator is not None and evaluator != expected_evaluator:
        fail(f"evaluation_report.json evaluator 不匹配: {evaluator!r} != {expected_evaluator!r}")
    if "summary" in data and data["summary"] is not None and not isinstance(data["summary"], str):
        fail("evaluation_report.summary 须为字符串或 null")
    if "extensions" in data and not isinstance(data["extensions"], Mapping):
        fail("evaluation_report.extensions 须为 JSON 对象")

    for idx, metric in enumerate(_require_list(data["metrics"], "evaluation_report.metrics", fail)):
        if not isinstance(metric, Mapping):
            fail(f"evaluation_report.metrics[{idx}] 须为 JSON 对象")
        _require_keys(metric, ("id", "label", "value", "unit"), f"evaluation_report.metrics[{idx}]", fail)

    for idx, chart in enumerate(_require_list(data["charts"], "evaluation_report.charts", fail)):
        if not isinstance(chart, Mapping):
            fail(f"evaluation_report.charts[{idx}] 须为 JSON 对象")
        _require_keys(
            chart,
            ("id", "title", "x_label", "y_label", "y_unit", "series"),
            f"evaluation_report.charts[{idx}]",
            fail,
        )

    for idx, table in enumerate(_require_list(data["tables"], "evaluation_report.tables", fail)):
        if not isinstance(table, Mapping):
            fail(f"evaluation_report.tables[{idx}] 须为 JSON 对象")
        _require_keys(
            table,
            ("id", "title", "columns", "rows"),
            f"evaluation_report.tables[{idx}]",
            fail,
        )

    return dict(data)


_FIN_EVAL_STR_FIELDS = (
    "status",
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
    "net_cashflows",
    "cost_items",
    "amounts",
    "cash_movements",
    "assets",
    "annual_operation",
    "monthly_demand",
    "annual_net_flows",
)
_FIN_EVAL_TAX_LIST_FIELDS = (
    "vat",
    "vat_rules",
    "refunds",
    "income",
    "depreciation",
    "loss_balances",
    "derived",
)


def validate_financial_evaluation_doc(data: Any) -> dict[str, Any]:
    """Validate canonical ``ies.financial-evaluation@1.0.0`` top-level structure & required fields."""
    fail = _default_raise
    if not isinstance(data, Mapping):
        fail("financial_evaluation.json 须为 JSON 对象")
    if data.get("schema") != FINANCIAL_EVALUATION_SCHEMA:
        fail(f"financial_evaluation.json schema 非法: {data.get('schema')!r}")
    if data.get("schema_version") != FINANCIAL_EVALUATION_VERSION:
        fail(f"financial_evaluation.json schema_version 非法: {data.get('schema_version')!r}")

    for key in _FIN_EVAL_STR_FIELDS:
        _require_str(data.get(key), f"financial_evaluation.{key}", fail)
    if not isinstance(data.get("profile_id"), str):
        fail("financial_evaluation.profile_id 须为字符串")
    for key, minimum in _FIN_EVAL_INT_MINS:
        val = data.get(key)
        if isinstance(val, bool) or not isinstance(val, int) or val < minimum:
            fail(f"financial_evaluation.{key} 须为 >= {minimum} 的整数，得到 {val!r}")
    discount_rate = data.get("discount_rate")
    if (
        isinstance(discount_rate, bool)
        or not isinstance(discount_rate, (int, float))
        or not math.isfinite(float(discount_rate))
    ):
        fail(f"financial_evaluation.discount_rate 须为有限数值，得到 {discount_rate!r}")
    for key in _FIN_EVAL_LIST_FIELDS:
        _require_list(data.get(key), f"financial_evaluation.{key}", fail)

    comparison = data.get("comparison")
    if (
        not isinstance(comparison, Mapping)
        or not isinstance(comparison.get("mode"), str)
        or not comparison["mode"]
    ):
        fail("financial_evaluation.comparison 须包含非空字符串 mode")

    tax_cash = data.get("tax_cash")
    if not isinstance(tax_cash, Mapping):
        fail("financial_evaluation.tax_cash 须为 JSON 对象")
    for key in _FIN_EVAL_TAX_LIST_FIELDS:
        _require_list(tax_cash.get(key), f"financial_evaluation.tax_cash.{key}", fail)

    evaluation = data.get("evaluation")
    if not isinstance(evaluation, Mapping):
        fail("financial_evaluation.evaluation 须为 JSON 对象")
    _require_list(evaluation.get("rows"), "financial_evaluation.evaluation.rows", fail)
    npv = evaluation.get("npv")
    if (
        isinstance(npv, bool)
        or not (
            (isinstance(npv, str) and bool(npv))
            or (isinstance(npv, (int, float)) and math.isfinite(float(npv)))
        )
    ):
        fail("financial_evaluation.evaluation 须包含有效 npv")
    _require_str(evaluation.get("irr_status"), "financial_evaluation.evaluation.irr_status", fail)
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
