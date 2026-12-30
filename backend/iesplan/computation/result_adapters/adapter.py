"""Universal F2 ResultAdapter running streaming restoration in an isolated spawn subprocess."""

from __future__ import annotations

import json
import math
import multiprocessing
import os
import shutil
import tempfile
import time
from array import array
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from multiprocessing.connection import Connection
from pathlib import Path
from typing import Any, NoReturn

import ijson

from iesplan.computation.bundle import (
    PARAMETERS_PATH,
    PRIMAL_SOLUTION_OUTPUT_PATH,
    VARIABLE_MAP_SCHEMA,
    VARIABLE_MAP_VERSION,
)
from iesplan.computation.contracts.outputs import validate_engineering_solution_doc
from iesplan.computation.errors import ComputationUnavailableError
from iesplan.computation.protocols import (
    MATH_STATUSES,
    ComputeResult,
    ExecutionReceipt,
    SolverBundle,
    StopProbe,
    check_finite_json,
    check_provider_ref,
    read_stop_reason,
)
from iesplan.core.content import CHUNK_BYTES, Content, MemoryContent, SizedContent, json_chunks

PRIMAL_SOLUTION_SCHEMA = "ies.primal-solution"
PRIMAL_SOLUTION_VERSION = "1.0.0"

ENGINEERING_SOLUTION_SCHEMA = "ies.engineering-solution"
ENGINEERING_SOLUTION_VERSION = "1.0.0"

DEFAULT_MEMORY_LIMIT_MB = 1024
DEFAULT_TIMEOUT_SECONDS = 300.0

_PRECISIONS = frozenset(("low", "medium", "high"))
_SOLVE_DOMAINS = frozenset(("original", "valid_relaxation", "restricted"))
_SOLVER_TERMINATION_REASONS = frozenset(
    ("optimal", "time_limit", "infeasible", "unbounded", "not_solved")
)
_VARIABLE_MAP_RECORD_TAGS = frozenset(
    (
        "column_names",
        "row_names",
        "epigraph",
        "epigraph_flows",
        "epigraph_end",
        "expression",
        "terms",
        "expression_end",
        "units",
        "component",
        "facts",
        "series",
        "positions",
        "fixed_values",
        "affine_values",
        "series_end",
        "sources",
        "source_group",
        "targets",
        "indices",
        "source_group_end",
    )
)
_HEADER_REQUIRED_KEYS = frozenset(
    (
        "schema",
        "schema_version",
        "assembly",
        "generator",
        "records",
        "column_count",
        "objective_offset",
        "objective_scale",
        "objective_unit",
        "outputs",
        "precision",
        "seed",
    )
)
_PRIMAL_REQUIRED_KEYS = frozenset(
    (
        "schema",
        "schema_version",
        "math_status",
        "termination_reason",
        "has_feasible_solution",
        "column_count",
        "objective_value",
        "best_bound",
        "relative_gap",
        "receipt",
    )
)


@dataclass(frozen=True, slots=True)
class FileContent:
    """Lazy chunk-streaming ``SizedContent`` backed by a durable filesystem path."""

    path: Path
    size_bytes: int

    def iter_chunks(self) -> Iterator[bytes]:
        with self.path.open("rb") as handle:
            while chunk := handle.read(CHUNK_BYTES):
                yield chunk


@dataclass(frozen=True, slots=True)
class RestorationOutcome:
    """Outcome from bounded-subprocess restoration carrying durable references."""

    compute_result: ComputeResult
    solution_path: Path
    solution_content: SizedContent
    solver_summary: Mapping[str, Any]
    child_pid: int | None
    planning_variables: tuple[Mapping[str, Any], ...] = ()
    hourly_path: Path | None = None
    hourly_content: SizedContent | None = None
    hourly_meta: Mapping[str, Any] | None = None

    def load_engineering_solution(self) -> dict[str, Any]:
        """Explicit convenience reader for tests/callers inspecting small solutions."""
        return json.loads(self.solution_path.read_text(encoding="utf-8"))


def _fail(message: str, *, reason: str = "result-protocol-failure") -> NoReturn:
    raise ComputationUnavailableError(f"结果还原失败: {message}", reason=reason)


def _reject_json_constant(token: str) -> NoReturn:
    _fail(f"禁止非有限 JSON 常量 {token!r}")


def _require_non_bool_int(value: object, label: str, *, minimum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        _fail(f"{label} 须为整数，得到 {value!r}")
    if minimum is not None and value < minimum:
        _fail(f"{label} 须 >= {minimum}，得到 {value!r}")
    return value


def _require_non_empty_str(value: object, label: str) -> str:
    if not isinstance(value, str) or not value:
        _fail(f"{label} 须为非空字符串，得到 {value!r}")
    return value


def _require_finite_float(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        _fail(f"{label} 须为有限数值，得到 {value!r}")
    try:
        num = float(value)
    except OverflowError as exc:
        _fail(f"{label} 非有限数值: {value!r}")
        raise AssertionError from exc
    if not math.isfinite(num):
        _fail(f"{label} 非有限数值: {value!r}")
    return num


def _normalize_json_number(value: object, label: str) -> int | float:
    if isinstance(value, Decimal):
        return _require_finite_float(value, label)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        _fail(f"{label} 须为有限数值，得到 {value!r}")
    if isinstance(value, float) and not math.isfinite(value):
        _fail(f"{label} 非有限数值: {value!r}")
    return value


def _require_optional_finite_float(value: object, label: str) -> float | None:
    if value is None:
        return None
    return _require_finite_float(value, label)


def _require_nonzero_scale(value: object, label: str) -> float:
    scale = _require_finite_float(value, label)
    if scale == 0.0:
        _fail(f"{label} 不能为 0")
    return scale


def _require_provider_ref(value: object, label: str) -> str:
    try:
        return check_provider_ref(value, label)
    except ValueError as exc:
        _fail(str(exc))


def _check_relative_path(path: object, label: str) -> str:
    text = _require_non_empty_str(path, label)
    if text.startswith("/") or "\\" in text:
        _fail(f"{label} 路径非法: {path!r}")
    segments = text.split("/")
    if any(seg in ("", ".", "..") for seg in segments):
        _fail(f"{label} 路径非法: {path!r}")
    return text


def _apply_affine(raw_value: float, *, scale: float, offset: float, label: str) -> float:
    val = scale * raw_value + offset
    if not math.isfinite(val):
        _fail(f"{label} 线性换算后非有限")
    return val


def _validate_resource_budgets(
    memory_limit_mb: int | None,
    timeout_seconds: float | None,
) -> tuple[int, float]:
    mem = DEFAULT_MEMORY_LIMIT_MB if memory_limit_mb is None else memory_limit_mb
    if isinstance(mem, bool) or not isinstance(mem, int) or mem <= 0:
        raise ValueError(f"memory_limit_mb 须为正整数，得到 {memory_limit_mb!r}")
    tmo = DEFAULT_TIMEOUT_SECONDS if timeout_seconds is None else timeout_seconds
    if (
        isinstance(tmo, bool)
        or not isinstance(tmo, (int, float))
        or not math.isfinite(float(tmo))
        or float(tmo) <= 0.0
    ):
        raise ValueError(f"timeout_seconds 须为有限正数，得到 {timeout_seconds!r}")
    return int(mem), float(tmo)


def _execution_status_from_receipt(status: str, termination_reason: str) -> str:
    if status == "succeeded":
        return "completed"
    if status == "process_failed":
        return "resource_exhausted" if termination_reason == "oom" else "failed"
    mapping = {
        "policy_rejected": "rejected",
        "rejected": "rejected",
        "failed": "failed",
        "resource_exhausted": "resource_exhausted",
        "output_protocol_failed": "protocol_failed",
        "protocol_failed": "protocol_failed",
        "timed_out": "timed_out",
        "cancelled": "cancelled",
        "fenced": "fenced",
    }
    if status not in mapping:
        _fail(f"未知回执状态: {status!r}")
    return mapping[status]


def _non_feasible_solution(
    *,
    math_status: str,
    termination_reason: str,
    objective_unit: str | None,
    solver_diagnostics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    summary: dict[str, Any] = {
        "termination_reason": termination_reason,
        "math_status": math_status,
        "has_feasible_solution": False,
        "objective_value": None,
        "objective_unit": objective_unit,
        "best_bound": None,
        "relative_gap": None,
    }
    if solver_diagnostics:
        summary["solver_diagnostics"] = solver_diagnostics
    return {
        "schema": ENGINEERING_SOLUTION_SCHEMA,
        "schema_version": ENGINEERING_SOLUTION_VERSION,
        "solver_summary": summary,
        "extensions": {},
    }


def _check_json_mapping(value: object, label: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        _fail(f"{label} 须为 JSON 对象")
    try:
        check_finite_json(value, label)
    except ValueError as exc:
        _fail(str(exc))
    return dict(value)


def _read_header(parameters_path: Path) -> dict[str, Any]:
    try:
        doc = json.loads(parameters_path.read_text(encoding="utf-8"), parse_constant=_reject_json_constant)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        _fail(f"读取参数头 {parameters_path} 失败: {exc}")
    if not isinstance(doc, Mapping):
        _fail("parameters.json 须为 JSON 对象")

    missing = sorted(_HEADER_REQUIRED_KEYS - set(doc))
    if missing:
        _fail(f"parameters.json 缺必需字段: {missing!r}")
    if doc["schema"] != VARIABLE_MAP_SCHEMA or doc["schema_version"] != VARIABLE_MAP_VERSION:
        _fail(f"parameters.json schema 非法: {doc.get('schema')!r}@{doc.get('schema_version')!r}")

    asm = doc["assembly"]
    if not isinstance(asm, Mapping):
        _fail("parameters.json.assembly 须为 JSON 对象")
    if asm.get("id") is not None:
        _require_non_empty_str(asm.get("id"), "parameters.json.assembly.id")
    _require_non_empty_str(asm.get("schema_version"), "parameters.json.assembly.schema_version")

    _require_provider_ref(doc["generator"], "parameters.json.generator")
    records_rel = _check_relative_path(doc["records"], "parameters.json.records")
    col_count = _require_non_bool_int(doc["column_count"], "parameters.json.column_count", minimum=0)
    obj_offset = _require_finite_float(doc["objective_offset"], "parameters.json.objective_offset")
    obj_scale = _require_nonzero_scale(doc["objective_scale"], "parameters.json.objective_scale")
    obj_unit = _require_non_empty_str(doc["objective_unit"], "parameters.json.objective_unit")

    outputs = doc["outputs"]
    if (
        not isinstance(outputs, list)
        or not outputs
        or any(not isinstance(item, str) or not item for item in outputs)
    ):
        _fail("parameters.json.outputs 须为非空字符串数组")
    if doc["precision"] not in _PRECISIONS:
        _fail(f"parameters.json.precision 非法: {doc['precision']!r}")
    if doc["seed"] is not None:
        _require_non_bool_int(doc["seed"], "parameters.json.seed")
    extensions_out: dict[str, Any] = {}
    if "extensions" in doc:
        extensions_out = _check_json_mapping(doc["extensions"], "parameters.json.extensions")

    return {
        "column_count": col_count,
        "objective_offset": obj_offset,
        "objective_scale": obj_scale,
        "objective_unit": obj_unit,
        "outputs": outputs,
        "records": records_rel,
        "extensions": extensions_out,
    }


def _validate_primal_receipt(receipt_obj: object) -> Mapping[str, Any]:
    if not isinstance(receipt_obj, Mapping):
        _fail("primal_solution.receipt 须为 JSON 对象")
    _require_provider_ref(receipt_obj.get("solver"), "primal_solution.receipt.solver")

    for ts_key in ("started_at", "ended_at"):
        if ts_key in receipt_obj:
            _require_non_empty_str(receipt_obj[ts_key], f"primal_solution.receipt.{ts_key}")
    if "elapsed_seconds" in receipt_obj:
        elapsed = _require_finite_float(
            receipt_obj["elapsed_seconds"],
            "primal_solution.receipt.elapsed_seconds",
        )
        if elapsed < 0.0:
            _fail("primal_solution.receipt.elapsed_seconds 须 >= 0")
    if "solve_domain" in receipt_obj and receipt_obj["solve_domain"] not in _SOLVE_DOMAINS:
        _fail(f"primal_solution.receipt.solve_domain 非法: {receipt_obj['solve_domain']!r}")
    if "original_model_verified" in receipt_obj and not isinstance(
        receipt_obj["original_model_verified"], bool
    ):
        _fail("primal_solution.receipt.original_model_verified 须为布尔值")
    for obj_key in ("solver_diagnostics", "extensions"):
        if obj_key in receipt_obj:
            _check_json_mapping(receipt_obj[obj_key], f"primal_solution.receipt.{obj_key}")
    return receipt_obj


def _stream_primal_solution(primal_path: Path, expected_columns: int) -> tuple[dict[str, Any], array]:
    """Stream ``primal_solution.json`` via ``ijson`` directly into compact ``array('d')``."""
    try:
        raw_size = primal_path.stat().st_size
    except OSError as exc:
        _fail(f"原变量解文件不可读: {exc}")
    if raw_size <= 0:
        _fail("primal_solution.json 不能为空")

    meta: dict[str, Any] = {}
    primals = array("d")
    saw_values = False

    in_root = False
    expect_values = False
    in_values = False
    root_key: str | None = None
    stack: list[Any] = []
    pending_keys: list[str | None] = []

    def _assign(value: Any) -> None:
        if not stack:
            assert root_key is not None
            if root_key in meta:
                _fail(f"primal_solution.json 存在重复字段 {root_key!r}")
            meta[root_key] = value
            return
        parent = stack[-1]
        if isinstance(parent, dict):
            key = pending_keys[-1]
            assert key is not None
            parent[key] = value
            pending_keys[-1] = None
        else:
            parent.append(value)

    try:
        with primal_path.open("rb") as handle:
            for _prefix, event, value in ijson.parse(handle, buf_size=CHUNK_BYTES):
                if not in_root:
                    if event != "start_map":
                        _fail("primal_solution.json 须为 JSON 对象")
                    in_root = True
                    continue

                if in_values:
                    if event == "end_array":
                        in_values = False
                        continue
                    if event != "number":
                        _fail(f"primal_solution.values 须为有限数值数组，得到 {event!r}")
                    primals.append(
                        _require_finite_float(value, f"primal_solution.values[{len(primals)}]")
                    )
                    continue

                if expect_values:
                    if event != "start_array":
                        _fail("primal_solution.values 须为数组")
                    expect_values = False
                    in_values = True
                    saw_values = True
                    continue

                if not stack:
                    if event == "end_map":
                        break
                    if event == "map_key":
                        root_key = value
                        if value == "values":
                            if saw_values:
                                _fail("primal_solution.json 存在重复 'values'")
                            expect_values = True
                        continue

                if event == "start_map":
                    new_map: dict[str, Any] = {}
                    stack.append(new_map)
                    pending_keys.append(None)
                elif event == "end_map":
                    finished = stack.pop()
                    pending_keys.pop()
                    _assign(finished)
                elif event == "map_key":
                    pending_keys[-1] = value
                elif event == "start_array":
                    new_list: list[Any] = []
                    stack.append(new_list)
                    pending_keys.append(None)
                elif event == "end_array":
                    finished_arr = stack.pop()
                    pending_keys.pop()
                    _assign(finished_arr)
                elif event == "number":
                    _assign(_normalize_json_number(value, f"primal_solution.{root_key or 'value'}"))
                elif event in ("null", "boolean", "string"):
                    _assign(value)
                else:
                    _fail(f"primal_solution.json 非法 JSON 事件: {event!r}")
    except ComputationUnavailableError:
        raise
    except (OSError, ijson.JSONError) as exc:
        _fail(f"primal_solution.json 解析失败: {exc}")

    if not meta and not saw_values:
        _fail("primal_solution.json 不能为空对象")
    if not saw_values:
        _fail("primal_solution.json 缺少必需字段: 'values'")
    missing = sorted(_PRIMAL_REQUIRED_KEYS - set(meta))
    if missing:
        _fail(f"primal_solution.json 缺必需字段: {missing!r}")
    if meta["schema"] != PRIMAL_SOLUTION_SCHEMA or meta["schema_version"] != PRIMAL_SOLUTION_VERSION:
        _fail(f"primal_solution schema 非法: {meta.get('schema')!r}@{meta.get('schema_version')!r}")
    if meta["math_status"] not in MATH_STATUSES:
        _fail(f"primal_solution.math_status 非法: {meta['math_status']!r}")
    if meta["termination_reason"] not in _SOLVER_TERMINATION_REASONS:
        _fail(f"primal_solution.termination_reason 非法: {meta['termination_reason']!r}")
    if not isinstance(meta["has_feasible_solution"], bool):
        _fail("primal_solution.has_feasible_solution 须为布尔值")
    primal_cols = _require_non_bool_int(meta["column_count"], "primal_solution.column_count", minimum=0)
    if primal_cols != expected_columns:
        _fail(f"primal_solution.column_count ({primal_cols}) 与 variable_map ({expected_columns}) 不一致")

    meta["objective_value"] = _require_optional_finite_float(
        meta["objective_value"], "primal_solution.objective_value"
    )
    meta["best_bound"] = _require_optional_finite_float(
        meta["best_bound"], "primal_solution.best_bound"
    )
    meta["relative_gap"] = _require_optional_finite_float(
        meta["relative_gap"], "primal_solution.relative_gap"
    )

    has_feasible = meta["has_feasible_solution"]
    if has_feasible != (meta["math_status"] in ("solved", "feasible")):
        _fail("primal_solution.has_feasible_solution 与 math_status 矛盾")
    if has_feasible:
        if len(primals) != expected_columns:
            _fail(f"primal_solution.values 长度 ({len(primals)}) 与 column_count ({expected_columns}) 不一致")
        if meta["objective_value"] is None:
            _fail("有可行解时 primal_solution.objective_value 不得为 null")
    elif len(primals) != 0:
        _fail("无可行解时 primal_solution.values 须为空数组")

    _validate_primal_receipt(meta["receipt"])
    if "extensions" in meta:
        _check_json_mapping(meta["extensions"], "primal_solution.extensions")
    return meta, primals


def _recover_variable_map_records(
    records_path: Path,
    primals: array,
    *,
    expected_columns: int,
) -> dict[str, Any]:
    expressions: dict[int, float] = {}
    expr_single_col: dict[int, int] = {}
    col_conv: dict[int, tuple[str, float, float]] = {}
    unit_var_count = 0
    device_series: dict[str, dict[str, Any]] = {}
    system_series: dict[str, dict[str, Any]] = {}
    facts: Any = None
    sources: dict[str, Any] | None = None
    column_names: list[str] = []
    row_names: list[str] = []

    current_expr_id: int | None = None
    total = 0.0
    term_count = 0
    single_col: int | None = None
    single_coeff = 0.0
    current_series: dict[str, Any] | None = None
    current_group: dict[str, Any] | None = None
    group_role: str | None = None

    def check_col(value: object, context: str) -> int:
        col = _require_non_bool_int(value, context, minimum=0)
        if col >= expected_columns:
            _fail(f"{context} 列索引越界: {col} >= {expected_columns}")
        return col

    def resolve_fact_node(node: Any) -> Any:
        if isinstance(node, Mapping):
            if "expression" in node and len(node) == 1:
                eid = _require_non_bool_int(node["expression"], "facts.expression", minimum=0)
                if eid not in expressions:
                    _fail(f"facts 引用未定义表达式 ID: {eid}")
                return expressions[eid]
            return {key: resolve_fact_node(val) for key, val in node.items()}
        if isinstance(node, list):
            return [resolve_fact_node(item) for item in node]
        return node

    def resolve_scale_value(scale_entry: Mapping[str, Any], unit: str, label: str) -> float:
        raw_node = scale_entry["value"]
        has_scale = "scale" in scale_entry
        has_offset = "offset" in scale_entry
        if has_scale != has_offset:
            _fail(f"{label} 须同时提供 scale 与 offset")
        if has_scale:
            raw_val = _require_finite_float(resolve_fact_node(raw_node), label)
            sc = _require_nonzero_scale(scale_entry["scale"], f"{label}.scale")
            off = _require_finite_float(scale_entry["offset"], f"{label}.offset")
            return _apply_affine(raw_val, scale=sc, offset=off, label=label)

        if isinstance(raw_node, Mapping) and "expression" in raw_node and len(raw_node) == 1:
            eid = _require_non_bool_int(raw_node["expression"], f"{label}.expression", minimum=0)
            if eid not in expressions:
                _fail(f"{label} 引用未定义表达式 ID: {eid}")
            col = expr_single_col.get(eid)
            if col is not None and col in col_conv and col_conv[col][0] == unit:
                _, sc, off = col_conv[col]
                return _apply_affine(expressions[eid], scale=sc, offset=off, label=label)

        _fail(f"{label} 缺少匹配目标单位 {unit!r} 的显式 scale/offset")

    try:
        with records_path.open("r", encoding="utf-8") as handle:
            for lineno, raw_line in enumerate(handle, start=1):
                stripped = raw_line.strip()
                if not stripped:
                    continue
                try:
                    record = json.loads(stripped, parse_constant=_reject_json_constant)
                except json.JSONDecodeError as exc:
                    _fail(f"{records_path}:{lineno} JSON 解析失败: {exc}")
                if not isinstance(record, list) or not record:
                    _fail(f"{records_path}:{lineno} 记录须为非空数组")
                tag = record[0]
                if not isinstance(tag, str) or tag not in _VARIABLE_MAP_RECORD_TAGS:
                    _fail(f"未知参数记录标签: {tag!r}")

                if tag == "column_names":
                    if len(record) < 2 or not isinstance(record[1], list):
                        _fail("column_names 记录须包含字符串列表")
                    column_names.extend(_require_non_empty_str(name, "column_names[]") for name in record[1])
                elif tag == "row_names":
                    if len(record) < 2 or not isinstance(record[1], list):
                        _fail("row_names 记录须包含字符串列表")
                    row_names.extend(_require_non_empty_str(name, "row_names[]") for name in record[1])
                elif tag == "expression":
                    if current_expr_id is not None:
                        _fail(f"expression {current_expr_id} 未闭合即开始新 expression")
                    if len(record) < 3:
                        _fail("expression 记录缺少 id 或 constant")
                    eid = _require_non_bool_int(record[1], "expression.id", minimum=0)
                    if eid in expressions:
                        _fail(f"重复的 expression ID: {eid}")
                    current_expr_id = eid
                    total = _require_finite_float(record[2], "expression.constant")
                    term_count = 0
                    single_col = None
                    single_coeff = 0.0
                elif tag == "terms":
                    if current_expr_id is None:
                        _fail("terms 缺少前置 expression")
                    if len(record) < 2 or not isinstance(record[1], list):
                        _fail("terms 记录须包含项列表")
                    for idx, pair in enumerate(record[1]):
                        if not isinstance(pair, list) or len(pair) != 2:
                            _fail(f"terms[{idx}] 须为二元数组")
                        col = check_col(pair[0], f"terms[{idx}][0]")
                        c_val = _require_finite_float(pair[1], f"terms[{idx}][1]")
                        total += c_val * primals[col]
                        if term_count == 0:
                            single_col = col
                            single_coeff = c_val
                        term_count += 1
                elif tag == "expression_end":
                    if current_expr_id is None:
                        _fail("expression_end 缺少前置 expression")
                    if term_count == 1 and single_col is not None and single_coeff == 1.0:
                        expr_single_col[current_expr_id] = single_col
                    expressions[current_expr_id] = total
                    current_expr_id = None
                elif tag == "units":
                    if len(record) < 2 or not isinstance(record[1], list):
                        _fail("units 记录须包含条目列表")
                    for idx, entry in enumerate(record[1]):
                        if not isinstance(entry, list) or len(entry) < 4:
                            _fail(f"units[{idx}] 须包含 [col, unit, scale, offset]")
                        col = check_col(entry[0], f"units[{idx}].col")
                        unit = _require_non_empty_str(entry[1], f"units[{idx}].unit")
                        scale = _require_nonzero_scale(entry[2], f"units[{idx}].scale")
                        offset = _require_finite_float(entry[3], f"units[{idx}].offset")
                        col_conv[col] = (unit, scale, offset)
                        unit_var_count += 1
                elif tag == "facts":
                    if len(record) < 2:
                        _fail("facts 记录缺少负载")
                    raw_facts = record[1]
                    if not isinstance(raw_facts, Mapping):
                        _fail("facts 须为 JSON 对象")
                    facts = _resolve_facts_payload(
                        raw_facts,
                        resolve_fact_node=resolve_fact_node,
                        resolve_scale_value=resolve_scale_value,
                    )
                elif tag == "series":
                    if current_series is not None:
                        _fail(f"series {current_series['series_id']!r} 未闭合即开始新 series")
                    if len(record) < 2:
                        _fail("series 记录缺少元数据")
                    meta = record[1]
                    if not isinstance(meta, Mapping):
                        _fail("series 元数据须为 JSON 对象")
                    sid = _require_non_empty_str(meta.get("series_id"), "series.series_id")
                    if sid in device_series or sid in system_series:
                        _fail(f"重复的 series_id: {sid!r}")
                    has_system = "block" in meta or "variable" in meta
                    has_device = "instance_id" in meta or "variable_id" in meta
                    if has_system == has_device:
                        _fail(
                            f"序列 {sid!r} 须严格声明设备身份(instance_id, variable_id)"
                            "或系统身份(block, variable)之一"
                        )
                    unit = _require_non_empty_str(meta.get("unit"), f"series.{sid}.unit")
                    scale = _require_nonzero_scale(meta.get("scale"), f"series.{sid}.scale")
                    offset = _require_finite_float(meta.get("offset"), f"series.{sid}.offset")
                    if has_system:
                        current_series = {
                            "kind": "system",
                            "series_id": sid,
                            "block": _require_non_empty_str(meta.get("block"), f"series.{sid}.block"),
                            "variable": _require_non_empty_str(
                                meta.get("variable"), f"series.{sid}.variable"
                            ),
                            "unit": unit,
                            "scale": scale,
                            "offset": offset,
                            "values": array("d"),
                        }
                    else:
                        current_series = {
                            "kind": "device",
                            "series_id": sid,
                            "instance_id": _require_non_empty_str(
                                meta.get("instance_id"), f"series.{sid}.instance_id"
                            ),
                            "variable_id": _require_non_empty_str(
                                meta.get("variable_id"), f"series.{sid}.variable_id"
                            ),
                            "unit": unit,
                            "scale": scale,
                            "offset": offset,
                            "values": array("d"),
                        }
                elif tag == "positions":
                    if current_series is None:
                        _fail("positions 缺少前置 series")
                    if len(record) < 2 or not isinstance(record[1], list):
                        _fail("positions 记录须包含列索引列表")
                    sc = current_series["scale"]
                    off = current_series["offset"]
                    sid = current_series["series_id"]
                    vals: array = current_series["values"]
                    for idx, pos in enumerate(record[1]):
                        col = check_col(pos, f"series.{sid}.positions[{idx}]")
                        vals.append(
                            _apply_affine(primals[col], scale=sc, offset=off, label=f"series.{sid}[{col}]")
                        )
                elif tag == "fixed_values":
                    if current_series is None:
                        _fail("fixed_values 缺少前置 series")
                    if len(record) < 2 or not isinstance(record[1], list):
                        _fail("fixed_values 记录须包含固定值列表")
                    sc = current_series["scale"]
                    off = current_series["offset"]
                    sid = current_series["series_id"]
                    vals = current_series["values"]
                    for idx, raw_val in enumerate(record[1]):
                        num = _require_finite_float(raw_val, f"series.{sid}.fixed_values[{idx}]")
                        vals.append(
                            _apply_affine(num, scale=sc, offset=off, label=f"series.{sid}.fixed[{idx}]")
                        )
                elif tag == "affine_values":
                    if current_series is None:
                        _fail("affine_values 缺少前置 series")
                    if len(record) < 2 or not isinstance(record[1], list):
                        _fail("affine_values 记录须包含仿射还原列表")
                    sc = current_series["scale"]
                    off = current_series["offset"]
                    sid = current_series["series_id"]
                    vals = current_series["values"]
                    for idx, entry in enumerate(record[1]):
                        if (
                            not isinstance(entry, list)
                            or len(entry) < 1
                            or (len(entry) - 1) % 2 != 0
                        ):
                            _fail(
                                f"series.{sid}.affine_values[{idx}] 须为 [const, col0, coeff0, ...]"
                            )
                        acc = _require_finite_float(
                            entry[0], f"series.{sid}.affine_values[{idx}][0]"
                        )
                        for j in range(1, len(entry), 2):
                            col = check_col(
                                entry[j], f"series.{sid}.affine_values[{idx}][{j}]"
                            )
                            coeff = _require_finite_float(
                                entry[j + 1], f"series.{sid}.affine_values[{idx}][{j + 1}]"
                            )
                            acc += coeff * primals[col]
                        vals.append(
                            _apply_affine(
                                acc, scale=sc, offset=off, label=f"series.{sid}.affine[{idx}]"
                            )
                        )
                elif tag == "series_end":
                    if current_series is None:
                        _fail("series_end 缺少前置 series")
                    sid = current_series["series_id"]
                    vals_arr: array = current_series["values"]
                    if current_series["kind"] == "system":
                        system_series[sid] = {
                            "block": current_series["block"],
                            "variable": current_series["variable"],
                            "unit": current_series["unit"],
                            "values": vals_arr,
                        }
                    else:
                        device_series[sid] = {
                            "instance_id": current_series["instance_id"],
                            "variable_id": current_series["variable_id"],
                            "unit": current_series["unit"],
                            "values": vals_arr,
                        }
                    current_series = None
                elif tag == "sources":
                    if len(record) < 2 or not isinstance(record[1], Mapping):
                        _fail("sources 记录须包含 JSON 对象")
                    sources = dict(record[1], groups=[])
                elif tag == "source_group":
                    if current_group is not None:
                        _fail("source_group 未闭合即开始新 source_group")
                    if sources is None:
                        _fail("source_group 缺少前置 sources")
                    if len(record) < 3:
                        _fail("source_group 记录缺少元数据或索引")
                    meta, compressed = record[1], record[2]
                    if not isinstance(meta, Mapping):
                        _fail("source_group 元数据须为 JSON 对象")
                    role = str(meta.get("role", ""))
                    group_role = role
                    current_group = dict(
                        meta,
                        targets=[],
                        indices=dict(compressed) if isinstance(compressed, Mapping) else [],
                    )
                elif tag == "targets":
                    if current_group is None or group_role is None:
                        _fail("targets 缺少前置 source_group")
                    if len(record) < 2 or not isinstance(record[1], list):
                        _fail("targets 记录须包含位置列表")
                    names = column_names if group_role.startswith("column:") else row_names
                    for pos in record[1]:
                        try:
                            current_group["targets"].append(names[int(pos)])
                        except (IndexError, TypeError, ValueError) as exc:
                            _fail(f"source_group targets 索引越界: {pos}")
                            raise AssertionError from exc
                elif tag == "indices":
                    if current_group is None:
                        _fail("indices 缺少前置 source_group")
                    if len(record) < 2 or not isinstance(record[1], list):
                        _fail("indices 记录须包含索引列表")
                    if not isinstance(current_group["indices"], list):
                        _fail("source_group indices 非列表，无法追加")
                    current_group["indices"].extend(record[1])
                elif tag == "source_group_end":
                    if current_group is None or sources is None:
                        _fail("source_group_end 缺少前置 source_group")
                    sources["groups"].append(current_group)
                    current_group = None
                    group_role = None
    except (OSError, UnicodeDecodeError) as exc:
        _fail(f"读取 {records_path} 失败: {exc}")

    if current_expr_id is not None:
        _fail(f"记录流结束时存在未闭合的 expression: {current_expr_id}")
    if current_series is not None:
        _fail(f"记录流结束时存在未闭合的 series: {current_series['series_id']!r}")
    if current_group is not None:
        _fail("记录流结束时存在未闭合的 source_group")

    return {
        "unit_var_count": unit_var_count,
        "facts": facts,
        "series": device_series,
        "system_series": system_series,
        "model_sources": sources,
    }


def _resolve_scale_entries(
    raw_entries: Sequence[Any],
    *,
    label: str,
    value_prefix: str,
    resolve_scale_value: Any,
) -> list[dict[str, Any]]:
    """Validate and convert scale entries into business-unit EngineeringSolution items."""
    scales_out: list[dict[str, Any]] = []
    for scale_entry in raw_entries:
        if not isinstance(scale_entry, Mapping):
            _fail(f"{label} 条目须为对象")
        for req in ("planning_variable_id", "value", "unit"):
            if req not in scale_entry:
                _fail(f"{label} 缺少字段: {req!r}")
        pname = _require_non_empty_str(
            scale_entry["planning_variable_id"],
            f"{label}.planning_variable_id",
        )
        unit = _require_non_empty_str(scale_entry["unit"], f"{label}.{pname}.unit")
        biz_val = resolve_scale_value(scale_entry, unit, f"{value_prefix}.{pname}")
        scales_out.append({"planning_variable_id": pname, "value": biz_val, "unit": unit})
    return scales_out


def _resolve_facts_payload(
    raw_facts: Mapping[str, Any],
    *,
    resolve_fact_node: Any,
    resolve_scale_value: Any,
) -> dict[str, Any]:
    if "construction_units" not in raw_facts or not isinstance(raw_facts["construction_units"], list):
        _fail("facts 缺少必需字段 construction_units")

    resolved_units: list[dict[str, Any]] = []
    for unit_entry in raw_facts["construction_units"]:
        if not isinstance(unit_entry, Mapping):
            _fail("facts.construction_units 条目须为 JSON 对象")
        for req in ("unit_id", "instance_id", "mode", "built", "scales"):
            if req not in unit_entry:
                _fail(f"construction_units 缺少必需字段: {req!r}")
        uid = _require_non_empty_str(unit_entry["unit_id"], "construction_units.unit_id")
        inst = _require_non_empty_str(
            unit_entry["instance_id"], f"construction_units[{uid!r}].instance_id"
        )
        mode = unit_entry["mode"]
        if mode not in ("mandatory", "optional", "excluded"):
            _fail(f"construction_units[{uid!r}].mode 非法: {mode!r}")

        built_raw = _require_finite_float(resolve_fact_node(unit_entry["built"]), f"{uid}.built")
        built = bool(round(built_raw))

        if not isinstance(unit_entry["scales"], list):
            _fail(f"construction_units[{uid!r}].scales 须为数组")
        scales_out = _resolve_scale_entries(
            unit_entry["scales"],
            label=f"construction_units[{uid!r}].scales",
            value_prefix=uid,
            resolve_scale_value=resolve_scale_value,
        )

        resolved_units.append(
            {
                "unit_id": uid,
                "instance_id": inst,
                "mode": mode,
                "built": built,
                "scales": scales_out,
            }
        )

    resolved_out: dict[str, Any] = {"construction_units": resolved_units}
    if "planning_variables" in raw_facts and raw_facts["planning_variables"] is not None:
        if not isinstance(raw_facts["planning_variables"], list):
            _fail("facts.planning_variables 须为数组")
        resolved_out["planning_variables"] = _resolve_scale_entries(
            raw_facts["planning_variables"],
            label="planning_variables",
            value_prefix="planning_variables",
            resolve_scale_value=resolve_scale_value,
        )
    return resolved_out


def _stream_engineering_solution_to_path(eng_sol: Mapping[str, Any], path: Path) -> int:
    """Write ``eng_sol`` (including ``array('d')`` series) directly to disk in 64KiB chunks."""
    path.parent.mkdir(parents=True, exist_ok=True)
    size_bytes = 0
    with path.open("wb") as handle:
        for chunk in json_chunks(eng_sol):
            handle.write(chunk)
            size_bytes += len(chunk)
        handle.write(b"\n")
        size_bytes += 1
    return size_bytes


def _extract_solution_projections_and_hourly(
    eng_sol: Mapping[str, Any],
    hourly_out_path: Path | None,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None, int]:
    """Extract compact planning variables + hourly metadata (and stream hourly JSON to disk)."""
    summary = eng_sol.get("solver_summary") or {}
    if not summary.get("has_feasible_solution", False):
        return [], None, 0

    planning_vars: list[dict[str, Any]] = []
    seen_pvars: set[str] = set()
    for unit in eng_sol.get("construction_units") or ():
        for sc in unit.get("scales") or ():
            pvar_id = sc.get("planning_variable_id")
            if pvar_id and str(pvar_id) not in seen_pvars:
                seen_pvars.add(str(pvar_id))
                planning_vars.append(
                    {"name": str(pvar_id), "value": sc["value"], "unit": sc.get("unit", "")}
                )
    for sc in eng_sol.get("planning_variables") or ():
        pvar_id = sc.get("planning_variable_id")
        if pvar_id and str(pvar_id) not in seen_pvars:
            seen_pvars.add(str(pvar_id))
            planning_vars.append(
                {"name": str(pvar_id), "value": sc["value"], "unit": sc.get("unit", "")}
            )

    identities: dict[str, dict[str, Any]] = {}
    units: dict[str, str] = {}
    data: dict[str, Any] = {}
    for kind, key in (("device", "series"), ("system", "system_series")):
        entries = eng_sol.get(key) or {}
        for sid in sorted(entries):
            entry = entries[sid]
            identities[sid] = {
                "series_id": sid,
                "kind": kind,
                **{k: v for k, v in entry.items() if k != "values"},
            }
            units[sid] = str(entry["unit"])
            if hourly_out_path is not None:
                data[sid] = entry["values"]

    if not identities:
        return planning_vars, None, 0

    ordered_ids = sorted(identities)
    first_src = (
        (eng_sol.get("series") or {}).get(ordered_ids[0])
        or (eng_sol.get("system_series") or {}).get(ordered_ids[0])
        or {}
    )
    rows = len(first_src.get("values") or ())
    hourly_meta: dict[str, Any] = {
        "fields": ordered_ids,
        "rows": rows,
        "series": [identities[sid] for sid in ordered_ids],
    }
    hourly_size_bytes = 0
    if hourly_out_path is not None:
        hourly_payload = {"data": data, "meta": {"units": units, "series": identities}}
        hourly_size_bytes = _stream_engineering_solution_to_path(hourly_payload, hourly_out_path)
    return planning_vars, hourly_meta, hourly_size_bytes


def _resolve_records_path(bundle_dir: Path, raw_records_ref: str) -> Path:
    if os.path.isabs(raw_records_ref):
        _fail(f"records 路径越界: {raw_records_ref!r}")
    bundle_root_lex = Path(os.path.abspath(bundle_dir))
    records_path = Path(os.path.abspath(bundle_root_lex / raw_records_ref))
    if records_path == bundle_root_lex or bundle_root_lex not in records_path.parents:
        _fail(f"records 路径越界: {raw_records_ref!r}")
    if not records_path.is_file():
        _fail(f"缺失参数记录文件: {raw_records_ref!r}")
    return records_path


def _evaluate_period_constraints(
    raw_spec: Any,
    primals: array,
    *,
    expected_columns: int,
) -> dict[str, Any]:
    """Stream-compute per-period LHS/RHS actuals, slacks, and binding flags from primal solution."""
    spec = _check_json_mapping(raw_spec, "parameters.json.extensions['ies.period_constraints']")
    raw_constraints = spec.get("constraints")
    if not isinstance(raw_constraints, list):
        _fail("ies.period_constraints.constraints 须为数组")

    def _eval_linear(const_val: object, terms_obj: object, label: str) -> float:
        base = _require_finite_float(const_val, f"{label}.constant")
        if not isinstance(terms_obj, list):
            _fail(f"{label}.terms 须为数组")
        parts = [base]
        for idx, pair in enumerate(terms_obj):
            if not isinstance(pair, list) or len(pair) != 2:
                _fail(f"{label}.terms[{idx}] 须为 [col, coeff] 二元组")
            col = _require_non_bool_int(pair[0], f"{label}.terms[{idx}][0]", minimum=0)
            if col >= expected_columns:
                _fail(f"{label}.terms[{idx}] 列索引越界: {col} >= {expected_columns}")
            coeff = _require_finite_float(pair[1], f"{label}.terms[{idx}][1]")
            parts.append(coeff * float(primals[col]))
        val = math.fsum(parts)
        if not math.isfinite(val):
            _fail(f"{label} 求值非有限: {val!r}")
        return 0.0 if val == 0.0 else val

    out_map: dict[str, dict[str, Any]] = {}
    for c_idx, item in enumerate(raw_constraints):
        c_label = f"ies.period_constraints.constraints[{c_idx}]"
        entry = _check_json_mapping(item, c_label)
        cid = _require_non_empty_str(entry.get("constraint_id"), f"{c_label}.constraint_id")
        scope = _require_non_empty_str(entry.get("scope"), f"{c_label}.scope")
        sense = _require_non_empty_str(entry.get("sense"), f"{c_label}.sense")
        if sense not in ("le", "ge", "eq"):
            _fail(f"{c_label}.sense 非法: {sense!r}")
        unit = _require_non_empty_str(entry.get("unit"), f"{c_label}.unit")
        scale = _require_nonzero_scale(entry.get("scale"), f"{c_label}.scale")
        offset = _require_finite_float(entry.get("offset", 0.0), f"{c_label}.offset")
        raw_periods = entry.get("periods")
        if not isinstance(raw_periods, list):
            _fail(f"{c_label}.periods 须为数组")

        periods_out: list[dict[str, Any]] = []
        for p_idx, p_raw in enumerate(raw_periods):
            p_label = f"{c_label}.periods[{p_idx}]"
            p_entry = _check_json_mapping(p_raw, p_label)
            period_id = p_entry.get("period")
            if period_id is not None:
                period_id = _require_non_bool_int(period_id, f"{p_label}.period", minimum=1)
            start_step = _require_non_bool_int(p_entry.get("start_step"), f"{p_label}.start_step", minimum=0)
            end_step = _require_non_bool_int(p_entry.get("end_step"), f"{p_label}.end_step", minimum=0)

            lhs_raw = _eval_linear(p_entry.get("lhs_constant"), p_entry.get("lhs_terms"), f"{p_label}.lhs")
            rhs_raw = _eval_linear(p_entry.get("rhs_constant"), p_entry.get("rhs_terms"), f"{p_label}.rhs")
            lhs_val = _apply_affine(lhs_raw, scale=scale, offset=offset, label=f"{p_label}.lhs_value")
            rhs_val = _apply_affine(rhs_raw, scale=scale, offset=offset, label=f"{p_label}.rhs_value")
            if sense == "le":
                slack = scale * (rhs_raw - lhs_raw)
            elif sense == "ge":
                slack = scale * (lhs_raw - rhs_raw)
            else:
                slack = abs(scale * (rhs_raw - lhs_raw))
            if slack == 0.0:
                slack = 0.0
            tol = 1e-6 * max(1.0, abs(lhs_val), abs(rhs_val))
            binding = True if sense == "eq" else (abs(slack) <= tol)
            periods_out.append(
                {
                    "period": period_id,
                    "start_step": start_step,
                    "end_step": end_step,
                    "lhs_value": lhs_val,
                    "rhs_value": rhs_val,
                    "slack": slack,
                    "binding": binding,
                }
            )
        out_map[cid] = {
            "constraint_id": cid,
            "scope": scope,
            "sense": sense,
            "unit": unit,
            "periods": periods_out,
        }

    return {
        "schema_version": str(spec.get("schema_version") or "1.0.0"),
        "constraints": out_map,
    }


def _evaluate_scalar_constraints(
    raw_spec: Any,
    primals: array,
    *,
    expected_columns: int,
) -> dict[str, Any]:
    """Stream-compute scalar_relation LHS/RHS actuals, slacks, and binding flags from primal solution."""
    spec = _check_json_mapping(raw_spec, "parameters.json.extensions['ies.scalar_constraints']")
    raw_constraints = spec.get("constraints")
    if not isinstance(raw_constraints, list):
        _fail("ies.scalar_constraints.constraints 须为数组")

    def _eval_linear(const_val: object, terms_obj: object, label: str) -> float:
        base = _require_finite_float(const_val, f"{label}.constant")
        if not isinstance(terms_obj, list):
            _fail(f"{label}.terms 须为数组")
        parts = [base]
        for idx, pair in enumerate(terms_obj):
            if not isinstance(pair, list) or len(pair) != 2:
                _fail(f"{label}.terms[{idx}] 须为 [col, coeff] 二元组")
            col = _require_non_bool_int(pair[0], f"{label}.terms[{idx}][0]", minimum=0)
            if col >= expected_columns:
                _fail(f"{label}.terms[{idx}] 列索引越界: {col} >= {expected_columns}")
            coeff = _require_finite_float(pair[1], f"{label}.terms[{idx}][1]")
            parts.append(coeff * float(primals[col]))
        val = math.fsum(parts)
        if not math.isfinite(val):
            _fail(f"{label} 求值非有限: {val!r}")
        return 0.0 if val == 0.0 else val

    out_map: dict[str, dict[str, Any]] = {}
    for c_idx, item in enumerate(raw_constraints):
        c_label = f"ies.scalar_constraints.constraints[{c_idx}]"
        entry = _check_json_mapping(item, c_label)
        cid = _require_non_empty_str(entry.get("constraint_id"), f"{c_label}.constraint_id")
        comparator = _require_non_empty_str(entry.get("comparator"), f"{c_label}.comparator")
        if comparator not in ("le", "ge", "eq"):
            _fail(f"{c_label}.comparator 非法: {comparator!r}")
        unit = _require_non_empty_str(entry.get("unit"), f"{c_label}.unit")
        scale = _require_nonzero_scale(entry.get("scale"), f"{c_label}.scale")
        offset = _require_finite_float(entry.get("offset", 0.0), f"{c_label}.offset")

        lhs_raw = _eval_linear(entry.get("lhs_constant"), entry.get("lhs_terms"), f"{c_label}.lhs")
        rhs_raw = _eval_linear(entry.get("rhs_constant"), entry.get("rhs_terms"), f"{c_label}.rhs")
        lhs_val = _apply_affine(lhs_raw, scale=scale, offset=offset, label=f"{c_label}.lhs_value")
        rhs_val = _apply_affine(rhs_raw, scale=scale, offset=offset, label=f"{c_label}.rhs_value")
        if comparator == "le":
            slack = scale * (rhs_raw - lhs_raw)
        elif comparator == "ge":
            slack = scale * (lhs_raw - rhs_raw)
        else:
            slack = abs(scale * (rhs_raw - lhs_raw))
        if slack == 0.0:
            slack = 0.0
        tol = 1e-6 * max(1.0, abs(lhs_val), abs(rhs_val))
        binding = True if comparator == "eq" else (abs(slack) <= tol)
        out_map[cid] = {
            "constraint_id": cid,
            "comparator": comparator,
            "unit": unit,
            "lhs_value": lhs_val,
            "rhs_value": rhs_val,
            "slack": slack,
            "binding": binding,
        }

    return {
        "schema_version": str(spec.get("schema_version") or "1.0.0"),
        "constraints": out_map,
    }


def _restore_in_current_process(
    parameters_path: Path,
    records_path: Path | None,
    bundle_dir: Path | None,
    primal_path: Path,
    solution_out_path: Path,
    hourly_out_path: Path | None = None,
) -> dict[str, Any]:
    """Execute streaming variable_map + primal_solution restoration and return compact metadata."""
    header = _read_header(parameters_path)
    if records_path is None:
        assert bundle_dir is not None
        records_path = _resolve_records_path(bundle_dir, header["records"])
    elif not records_path.is_file():
        _fail(f"缺失参数记录文件: {header['records']!r}")

    primal_meta, primals = _stream_primal_solution(primal_path, header["column_count"])
    math_status = str(primal_meta["math_status"])
    termination_reason = str(primal_meta["termination_reason"])
    has_feasible = bool(primal_meta["has_feasible_solution"])
    primal_receipt = primal_meta["receipt"]
    solve_domain = str(primal_receipt.get("solve_domain", "original"))

    diagnostics: dict[str, Any] = {}
    for key in ("solve_domain", "original_model_verified"):
        if key in primal_receipt:
            diagnostics[key] = primal_receipt[key]
    if isinstance(primal_receipt.get("solver_diagnostics"), Mapping):
        diagnostics.update(primal_receipt["solver_diagnostics"])

    if not has_feasible:
        eng_sol = _non_feasible_solution(
            math_status=math_status,
            termination_reason=termination_reason,
            objective_unit=header["objective_unit"],
            solver_diagnostics=diagnostics or None,
        )
        size_bytes = _stream_engineering_solution_to_path(eng_sol, solution_out_path)
        meta_summary = {
            k: v for k, v in eng_sol["solver_summary"].items() if k != "solver_diagnostics"
        }
        return {
            "math_status": math_status,
            "has_feasible_solution": False,
            "solver_summary": meta_summary,
            "solution_size_bytes": size_bytes,
        }

    obj_scale = header["objective_scale"]
    obj_offset = header["objective_offset"]
    business_obj = _apply_affine(
        float(primal_meta["objective_value"]),
        scale=obj_scale,
        offset=obj_offset,
        label="objective_value",
    )
    if solve_domain == "restricted":
        business_bound: float | None = None
        relative_gap: float | None = None
    else:
        raw_bound = primal_meta["best_bound"]
        business_bound = (
            _apply_affine(float(raw_bound), scale=obj_scale, offset=obj_offset, label="best_bound")
            if raw_bound is not None
            else None
        )
        raw_gap = primal_meta["relative_gap"]
        relative_gap = float(raw_gap) if raw_gap is not None else None

    scalar_summary: dict[str, Any] = {
        "termination_reason": termination_reason,
        "math_status": math_status,
        "has_feasible_solution": True,
        "objective_value": business_obj,
        "objective_unit": header["objective_unit"],
        "best_bound": business_bound,
        "relative_gap": relative_gap,
    }
    solver_summary = (
        {**scalar_summary, "solver_diagnostics": diagnostics} if diagnostics else dict(scalar_summary)
    )

    recovered = _recover_variable_map_records(
        records_path,
        primals,
        expected_columns=header["column_count"],
    )
    facts_payload = recovered["facts"]
    if not isinstance(facts_payload, Mapping) or "construction_units" not in facts_payload:
        _fail("有可行解时 variable_map 缺少 facts.construction_units")

    solution_extensions: dict[str, Any] = {}
    header_exts = header.get("extensions") or {}
    if "ies.period_constraints" in header_exts:
        solution_extensions["ies.period_constraints"] = _evaluate_period_constraints(
            header_exts["ies.period_constraints"],
            primals,
            expected_columns=header["column_count"],
        )
    if "ies.scalar_constraints" in header_exts:
        solution_extensions["ies.scalar_constraints"] = _evaluate_scalar_constraints(
            header_exts["ies.scalar_constraints"],
            primals,
            expected_columns=header["column_count"],
        )

    eng_sol: dict[str, Any] = {
        "schema": ENGINEERING_SOLUTION_SCHEMA,
        "schema_version": ENGINEERING_SOLUTION_VERSION,
        "solver_summary": solver_summary,
        "construction_units": facts_payload["construction_units"],
        "series": recovered["series"],
        "system_series": recovered["system_series"],
        "extensions": solution_extensions,
    }
    if "planning_variables" in facts_payload:
        eng_sol["planning_variables"] = facts_payload["planning_variables"]
    if recovered["model_sources"] is not None:
        eng_sol["model_sources"] = recovered["model_sources"]

    metrics_out: dict[str, Any] | None = None
    if "metrics" in header["outputs"]:
        metrics_out = {
            "termination_reason": termination_reason,
            "math_status": math_status,
            "objective_value": business_obj,
            "objective_unit": header["objective_unit"],
            "num_variables": recovered["unit_var_count"],
        }
        eng_sol["metrics"] = metrics_out

    size_bytes = _stream_engineering_solution_to_path(eng_sol, solution_out_path)
    planning_vars, hourly_meta, hourly_size_bytes = _extract_solution_projections_and_hourly(
        eng_sol, hourly_out_path
    )
    meta_out: dict[str, Any] = {
        "math_status": math_status,
        "has_feasible_solution": True,
        "solver_summary": scalar_summary,
        "solution_size_bytes": size_bytes,
        "planning_variables": planning_vars,
    }
    if hourly_meta is not None:
        meta_out["hourly_meta"] = hourly_meta
        meta_out["hourly_size_bytes"] = hourly_size_bytes
    if metrics_out is not None:
        meta_out["metrics"] = metrics_out
    return meta_out


def _subprocess_restore_entry(
    parameters_path_str: str,
    records_path_str: str | None,
    bundle_dir_str: str | None,
    primal_path_str: str,
    solution_out_str: str,
    hourly_out_str: str | None,
    conn: Connection,
) -> None:
    """Spawned child-process entrypoint releasing intermediate heap allocations on exit."""
    try:
        meta_out = _restore_in_current_process(
            Path(parameters_path_str),
            Path(records_path_str) if records_path_str else None,
            Path(bundle_dir_str) if bundle_dir_str else None,
            Path(primal_path_str),
            Path(solution_out_str),
            Path(hourly_out_str) if hourly_out_str else None,
        )
        conn.send(meta_out)
    except ComputationUnavailableError as exc:
        conn.send({"error": str(exc), "reason": exc.reason})
    except MemoryError as exc:
        conn.send({"error": f"受限子进程内存超限: {exc}", "reason": "resource_exhausted"})
    finally:
        conn.close()


def _subprocess_project_entry(
    sol_path_str: str,
    hourly_out_str: str | None,
    outputs: tuple[str, ...],
    conn: Connection,
) -> None:
    """Spawned child-process projection releasing engineering-solution DOM allocations on exit."""
    try:
        sol_path = Path(sol_path_str)
        hourly_output_path = Path(hourly_out_str) if hourly_out_str else None
        try:
            doc = json.loads(
                sol_path.read_text(encoding="utf-8"), parse_constant=_reject_json_constant
            )
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            _fail(f"读取工程解失败: {exc}")
        validate_engineering_solution_doc(doc, on_error=_fail)
        summary = doc["solver_summary"]
        has_feasible = bool(summary["has_feasible_solution"])
        if has_feasible:
            planning_vars, hourly_meta, hourly_size_bytes = _extract_solution_projections_and_hourly(
                doc, hourly_output_path
            )
        else:
            planning_vars, hourly_meta, hourly_size_bytes = [], None, 0
        meta_out: dict[str, Any] = {
            "math_status": str(summary["math_status"]),
            "has_feasible_solution": has_feasible,
            "solver_summary": dict(summary),
            "solution_size_bytes": sol_path.stat().st_size,
            "planning_variables": planning_vars,
        }
        if hourly_meta is not None:
            meta_out["hourly_meta"] = hourly_meta
            meta_out["hourly_size_bytes"] = hourly_size_bytes
        if "metrics" in outputs and isinstance(doc.get("metrics"), Mapping):
            meta_out["metrics"] = dict(doc["metrics"])
        conn.send(meta_out)
    except ComputationUnavailableError as exc:
        conn.send({"error": str(exc), "reason": exc.reason})
    except MemoryError as exc:
        conn.send({"error": f"受限子进程内存超限: {exc}", "reason": "resource_exhausted"})
    finally:
        conn.close()


def _terminate_process(proc: multiprocessing.Process) -> None:
    if proc.is_alive():
        proc.terminate()
        proc.join(timeout=0.5)
    if proc.is_alive():
        proc.kill()
        proc.join(timeout=1.0)


def _check_stop_and_deadline(
    stop: StopProbe | None,
    deadline: float,
    phase: str,
) -> None:
    stop_reason = read_stop_reason(stop)
    if stop_reason is not None:
        raise ComputationUnavailableError(f"结果还原{phase}已停止: {stop_reason}", reason=stop_reason)
    if time.monotonic() > deadline:
        raise ComputationUnavailableError(f"结果还原{phase}超时", reason="timed_out")


def _stream_content_to_path(
    content: Content | bytes,
    dest: Path,
    *,
    stop: StopProbe | None,
    deadline: float,
) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    raw = MemoryContent(content) if isinstance(content, bytes) else content
    dest.unlink(missing_ok=True)
    with dest.open("wb") as handle:
        for chunk in raw.iter_chunks():
            _check_stop_and_deadline(stop, deadline, "输入准备阶段")
            handle.write(chunk)
    _check_stop_and_deadline(stop, deadline, "输入准备阶段")


def _existing_readable_path(content: Content | bytes) -> Path | None:
    """Return existing local file path exposed by a file-backed Content handle, if any."""
    src = getattr(content, "path", None)
    if isinstance(src, Path) and src.is_file():
        return src
    return None


def _allocate_solution_path(solution_output_path: Path | None) -> tuple[Path, Path | None]:
    if solution_output_path is not None:
        sol_path = Path(solution_output_path)
        sol_path.parent.mkdir(parents=True, exist_ok=True)
        return sol_path, None
    out_dir = Path(tempfile.mkdtemp(prefix="ies-eng-solution-"))
    return out_dir / "engineering_solution.json", out_dir


def _run_spawn_entry(
    target: Any,
    args: tuple[Any, ...],
    *,
    deadline: float,
    stop: StopProbe | None,
) -> tuple[dict[str, Any], int | None]:
    """Run ``target`` in a minimal ``spawn`` child process and receive compact metadata over Pipe."""
    ctx = multiprocessing.get_context("spawn")
    parent_conn, child_conn = ctx.Pipe(duplex=False)
    proc = ctx.Process(target=target, args=(*args, child_conn), daemon=False)
    proc.start()
    child_conn.close()
    child_pid = proc.pid
    meta_doc: dict[str, Any] | None = None
    try:
        while True:
            stop_reason = read_stop_reason(stop)
            if stop_reason is not None:
                _terminate_process(proc)
                raise ComputationUnavailableError(
                    f"结果还原运行中被停止: {stop_reason}",
                    reason=stop_reason,
                )
            if time.monotonic() > deadline:
                _terminate_process(proc)
                raise ComputationUnavailableError("结果还原受限子进程超时", reason="timed_out")
            ready = parent_conn.poll(0.02)
            if ready or not proc.is_alive():
                if ready or parent_conn.poll():
                    try:
                        meta_doc = parent_conn.recv()
                    except EOFError:
                        meta_doc = None
                break
        proc.join(timeout=1.0)
        if proc.is_alive():
            _terminate_process(proc)
    except BaseException:
        _terminate_process(proc)
        raise
    finally:
        parent_conn.close()

    if meta_doc is not None and "error" in meta_doc:
        err_msg = str(meta_doc["error"])
        err_reason = str(meta_doc.get("reason") or "result-protocol-failure")
        if err_msg.startswith("结果还原失败: "):
            raise ComputationUnavailableError(err_msg, reason=err_reason)
        _fail(err_msg, reason=err_reason)
    if proc.exitcode != 0 or meta_doc is None:
        reason = "resource_exhausted" if proc.exitcode in (-9, -11) else "result-protocol-failure"
        _fail(f"受限子进程异常退出 (exitcode={proc.exitcode})", reason=reason)
    return meta_doc, child_pid


def _outcome_from_meta_doc(
    *,
    meta_doc: Mapping[str, Any],
    bundle_id: object,
    receipt_id: object,
    sol_path: Path,
    hourly_path: Path | None,
    child_pid: int | None,
) -> RestorationOutcome:
    sol_size = int(meta_doc.get("solution_size_bytes", sol_path.stat().st_size))
    outputs_meta: dict[str, Any] = {
        "solver_summary": dict(meta_doc["solver_summary"]),
        "engineering_solution_path": str(sol_path),
        "engineering_solution_size_bytes": sol_size,
    }
    if "metrics" in meta_doc:
        outputs_meta["metrics"] = dict(meta_doc["metrics"])
    hourly_meta = meta_doc.get("hourly_meta")
    resolved_hourly_path: Path | None = None
    resolved_hourly_content: SizedContent | None = None
    if hourly_meta is not None and hourly_path is not None and hourly_path.is_file():
        hourly_size = int(meta_doc.get("hourly_size_bytes", hourly_path.stat().st_size))
        resolved_hourly_path = hourly_path
        resolved_hourly_content = FileContent(hourly_path, hourly_size)
    return RestorationOutcome(
        compute_result=ComputeResult(
            bundle_id=str(bundle_id),
            receipt_id=str(receipt_id),
            execution_status="completed",
            math_status=str(meta_doc["math_status"]),
            outputs=outputs_meta,
        ),
        solution_path=sol_path,
        solution_content=FileContent(sol_path, sol_size),
        solver_summary=dict(meta_doc["solver_summary"]),
        child_pid=child_pid,
        planning_variables=tuple(meta_doc.get("planning_variables") or ()),
        hourly_path=resolved_hourly_path,
        hourly_content=resolved_hourly_content,
        hourly_meta=dict(hourly_meta) if isinstance(hourly_meta, Mapping) else None,
    )


def _restore_paths_validated(
    *,
    parameters_path: Path,
    records_path: Path | None,
    bundle_dir: Path | None,
    primal_path: Path,
    receipt: ExecutionReceipt | Mapping[str, Any],
    solution_output_path: Path | None,
    hourly_output_path: Path | None,
    deadline: float,
    stop: StopProbe | None,
) -> RestorationOutcome:
    bundle_id = receipt["bundle_id"] if isinstance(receipt, Mapping) else receipt.bundle_id
    receipt_id = receipt["receipt_id"] if isinstance(receipt, Mapping) else receipt.receipt_id
    receipt_status = receipt["status"] if isinstance(receipt, Mapping) else receipt.status
    term_reason = (
        str(receipt.get("termination_reason", ""))
        if isinstance(receipt, Mapping)
        else receipt.termination_reason
    )
    exec_status = _execution_status_from_receipt(str(receipt_status), term_reason)

    _check_stop_and_deadline(stop, deadline, "启动前")

    sol_path, owned_tmp_dir = _allocate_solution_path(solution_output_path)
    try:
        if receipt_status != "succeeded":
            eng_sol = _non_feasible_solution(
                math_status="not_solved",
                termination_reason="not_solved",
                objective_unit=None,
            )
            size_bytes = _stream_engineering_solution_to_path(eng_sol, sol_path)
            outputs_meta: dict[str, Any] = {
                "solver_summary": dict(eng_sol["solver_summary"]),
                "engineering_solution_path": str(sol_path),
                "engineering_solution_size_bytes": size_bytes,
            }
            return RestorationOutcome(
                compute_result=ComputeResult(
                    bundle_id=str(bundle_id),
                    receipt_id=str(receipt_id),
                    execution_status=exec_status,
                    math_status="not_solved",
                    outputs=outputs_meta,
                ),
                solution_path=sol_path,
                solution_content=FileContent(sol_path, size_bytes),
                solver_summary=dict(eng_sol["solver_summary"]),
                child_pid=None,
            )

        hourly_str = str(hourly_output_path) if hourly_output_path is not None else None
        meta_doc, child_pid = _run_spawn_entry(
            _subprocess_restore_entry,
            (
                str(parameters_path),
                str(records_path) if records_path is not None else None,
                str(bundle_dir) if bundle_dir is not None else None,
                str(primal_path),
                str(sol_path),
                hourly_str,
            ),
            deadline=deadline,
            stop=stop,
        )
        if not sol_path.is_file():
            _fail("受限子进程未产出 solution.json")
        return _outcome_from_meta_doc(
            meta_doc=meta_doc,
            bundle_id=bundle_id,
            receipt_id=receipt_id,
            sol_path=sol_path,
            hourly_path=hourly_output_path,
            child_pid=child_pid,
        )
    except BaseException:
        if owned_tmp_dir is not None:
            shutil.rmtree(owned_tmp_dir, ignore_errors=True)
        raise


def project_engineering_solution(
    solution_content: Content | bytes,
    *,
    bundle_id: str,
    receipt_id: str,
    outputs: Sequence[str] = ("solution", "metrics"),
    solution_output_path: Path | None = None,
    hourly_output_path: Path | None = None,
    memory_limit_mb: int | None = None,
    timeout_seconds: float | None = None,
    stop: StopProbe | None = None,
) -> RestorationOutcome:
    """Validate and project canonical ``ies.engineering-solution@1.0.0`` in a ``spawn`` child."""
    _eff_mem_mb, eff_timeout_s = _validate_resource_budgets(memory_limit_mb, timeout_seconds)
    deadline = time.monotonic() + eff_timeout_s
    _check_stop_and_deadline(stop, deadline, "启动前")

    src_path = _existing_readable_path(solution_content)
    if solution_output_path is None and src_path is not None:
        sol_path, owned_tmp_dir = src_path, None
    else:
        sol_path, owned_tmp_dir = _allocate_solution_path(solution_output_path)
    try:
        if src_path is not None and sol_path != src_path:
            if sol_path.resolve() != src_path.resolve():
                sol_path.unlink(missing_ok=True)
                shutil.copyfile(src_path, sol_path)
        elif src_path is None:
            _stream_content_to_path(solution_content, sol_path, stop=stop, deadline=deadline)

        hourly_str = str(hourly_output_path) if hourly_output_path is not None else None
        meta_out, child_pid = _run_spawn_entry(
            _subprocess_project_entry,
            (str(sol_path), hourly_str, tuple(outputs)),
            deadline=deadline,
            stop=stop,
        )
        return _outcome_from_meta_doc(
            meta_doc=meta_out,
            bundle_id=bundle_id,
            receipt_id=receipt_id,
            sol_path=sol_path,
            hourly_path=hourly_output_path,
            child_pid=child_pid,
        )
    except BaseException:
        if owned_tmp_dir is not None:
            shutil.rmtree(owned_tmp_dir, ignore_errors=True)
        raise


class ResultAdapter:
    """Universal 1.2.0 ResultAdapter restoring ``ies.primal-solution@1.0.0`` via spawn subprocess."""

    __slots__ = ()

    def restore_with_outcome(
        self,
        bundle: SolverBundle,
        receipt: ExecutionReceipt | Mapping[str, Any],
        outputs: Mapping[str, object],
        *,
        solution_output_path: Path | None = None,
        hourly_output_path: Path | None = None,
        memory_limit_mb: int | None = None,
        timeout_seconds: float | None = None,
        stop: StopProbe | None = None,
    ) -> RestorationOutcome:
        """Reuse file-backed inputs directly or stream memory inputs, then restore in spawn child."""
        if not isinstance(bundle, SolverBundle):
            raise TypeError(f"bundle 须为 SolverBundle，得到 {type(bundle).__name__}")
        _, eff_timeout_s = _validate_resource_budgets(memory_limit_mb, timeout_seconds)
        deadline = time.monotonic() + eff_timeout_s
        _check_stop_and_deadline(stop, deadline, "启动前")

        receipt_status = receipt["status"] if isinstance(receipt, Mapping) else receipt.status
        if receipt_status != "succeeded":
            return _restore_paths_validated(
                parameters_path=Path("."),
                records_path=None,
                bundle_dir=Path("."),
                primal_path=Path("."),
                receipt=receipt,
                solution_output_path=solution_output_path,
                hourly_output_path=hourly_output_path,
                deadline=deadline,
                stop=stop,
            )

        primal_raw = outputs.get(PRIMAL_SOLUTION_OUTPUT_PATH)
        if not isinstance(primal_raw, (Content, bytes)):
            _fail(f"声明输出缺失: {PRIMAL_SOLUTION_OUTPUT_PATH}")
        params_raw = bundle.files.get(PARAMETERS_PATH)
        if not isinstance(params_raw, (Content, bytes)):
            _fail(f"缺失参数头文件: {PARAMETERS_PATH}")

        params_path = _existing_readable_path(params_raw)
        primal_path = _existing_readable_path(primal_raw)

        if params_path is not None and primal_path is not None:
            header = _read_header(params_path)
            records_rel = header["records"]
            records_raw = bundle.files.get(records_rel)
            if not isinstance(records_raw, (Content, bytes)):
                _fail(f"缺失参数记录文件: {records_rel!r}")
            records_path = _existing_readable_path(records_raw)
            if records_path is not None:
                return _restore_paths_validated(
                    parameters_path=params_path,
                    records_path=records_path,
                    bundle_dir=None,
                    primal_path=primal_path,
                    receipt=receipt,
                    solution_output_path=solution_output_path,
                    hourly_output_path=hourly_output_path,
                    deadline=deadline,
                    stop=stop,
                )

        with tempfile.TemporaryDirectory(prefix="ies-bundle-restore-") as tmp_dir:
            root = Path(tmp_dir)
            if params_path is None:
                params_path = root / PARAMETERS_PATH
                _stream_content_to_path(params_raw, params_path, stop=stop, deadline=deadline)
            header = _read_header(params_path)
            records_rel = header["records"]
            records_raw = bundle.files.get(records_rel)
            if not isinstance(records_raw, (Content, bytes)):
                _fail(f"缺失参数记录文件: {records_rel!r}")
            records_path = _existing_readable_path(records_raw)
            if records_path is None:
                records_path = root / records_rel
                _stream_content_to_path(records_raw, records_path, stop=stop, deadline=deadline)
            if primal_path is None:
                primal_path = root / PRIMAL_SOLUTION_OUTPUT_PATH
                _stream_content_to_path(primal_raw, primal_path, stop=stop, deadline=deadline)
            return _restore_paths_validated(
                parameters_path=params_path,
                records_path=records_path,
                bundle_dir=None,
                primal_path=primal_path,
                receipt=receipt,
                solution_output_path=solution_output_path,
                hourly_output_path=hourly_output_path,
                deadline=deadline,
                stop=stop,
            )


__all__ = [
    "DEFAULT_MEMORY_LIMIT_MB",
    "DEFAULT_TIMEOUT_SECONDS",
    "ENGINEERING_SOLUTION_SCHEMA",
    "ENGINEERING_SOLUTION_VERSION",
    "FileContent",
    "PRIMAL_SOLUTION_SCHEMA",
    "PRIMAL_SOLUTION_VERSION",
    "RestorationOutcome",
    "ResultAdapter",
    "project_engineering_solution",
]
