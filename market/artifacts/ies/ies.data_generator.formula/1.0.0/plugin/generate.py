"""Official `ies.data_generator.formula@1.0.0` (Formula Series Synthesizer) plugin.

Zero SDK dependency: uses only Python stdlib + NumPy from `pies-plugin-base`.
Evaluates a strictly whitelisted mathematical AST element-wise across 1..K
equal-length, same-resolution upstream columns (`data_raw` or `data_full`).
"""

from __future__ import annotations

import ast
import csv
import functools
import json
import keyword
import math
import os
import re
from pathlib import Path
from typing import Any

import numpy as np

_ALIAS_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")
_ALLOWED_FUNCTIONS = frozenset(
    {
        "abs",
        "min",
        "max",
        "clip",
        "round",
        "floor",
        "ceil",
        "sqrt",
        "pow",
        "exp",
        "log",
        "sin",
        "cos",
        "if_else",
    }
)
_BUILTIN_VARS = frozenset({"step", "hour_of_day", "day_of_year", "month", "year"})
_FUNC_ARITY: dict[str, tuple[int, int | None]] = {
    "abs": (1, 1),
    "min": (2, None),
    "max": (2, None),
    "clip": (3, 3),
    "round": (1, 2),
    "floor": (1, 1),
    "ceil": (1, 1),
    "sqrt": (1, 1),
    "pow": (2, 2),
    "exp": (1, 1),
    "log": (1, 1),
    "sin": (1, 1),
    "cos": (1, 1),
    "if_else": (3, 3),
}


def _resolve_input_path(work_in: Path, declared_path: str) -> Path:
    if declared_path.startswith("/work/in/"):
        return work_in / declared_path.removeprefix("/work/in/")
    p = Path(declared_path)
    return p if p.is_absolute() else work_in / p


def _read_column(csv_path: Path, column: str) -> tuple[np.ndarray, str | None]:
    raw_lines = csv_path.read_text(encoding="utf-8").splitlines()
    csv_resolution: str | None = None
    data_lines: list[str] = []
    for ln in raw_lines:
        stripped = ln.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            header = stripped[1:].strip()
            if header.startswith("resolution:"):
                csv_resolution = header.split(":", 1)[1].strip() or None
            continue
        data_lines.append(ln)
    reader = csv.DictReader(data_lines)
    if reader.fieldnames is None or column not in reader.fieldnames:
        raise ValueError(f"Upstream CSV {csv_path} does not contain column {column!r}")
    values = [float(row[column]) for row in reader]
    if not values:
        raise ValueError(f"Upstream CSV {csv_path} column {column!r} has no rows")
    arr = np.asarray(values, dtype=np.float64)
    if not np.all(np.isfinite(arr)):
        raise ValueError(f"Upstream CSV {csv_path} column {column!r} contains non-finite values")
    return arr, csv_resolution


def _build_calendar_vars(n: int, start_year: int, step_hours: float) -> dict[str, np.ndarray]:
    step_minutes = int(round(step_hours * 60.0))
    if step_minutes <= 0:
        raise ValueError(f"Invalid step_duration_hours: {step_hours!r}")
    steps_int = np.arange(n, dtype=np.int64)
    origin = np.datetime64(f"{start_year:04d}-01-01T00:00", "m")
    ts_min = origin + steps_int * np.timedelta64(step_minutes, "m")
    ts_day = ts_min.astype("datetime64[D]")
    ts_month = ts_min.astype("datetime64[M]")
    ts_year = ts_min.astype("datetime64[Y]")

    year = (ts_year.astype(np.int64) + 1970).astype(np.float64)
    month = (ts_month.astype(np.int64) % 12 + 1).astype(np.float64)
    day_of_year = ((ts_day - ts_year.astype("datetime64[D]")).astype(np.int64) + 1).astype(
        np.float64
    )
    hour_of_day = ((ts_min - ts_day.astype("datetime64[m]")).astype(np.int64) / 60.0).astype(
        np.float64
    )
    return {
        "step": steps_int.astype(np.float64),
        "hour_of_day": hour_of_day,
        "day_of_year": day_of_year,
        "month": month,
        "year": year,
    }


def _as_bool(val: Any) -> np.ndarray | np.bool_:
    arr = np.asarray(val)
    if arr.dtype == np.bool_:
        return arr
    return arr != 0.0


def _slice_env(env: dict[str, np.ndarray], mask: np.ndarray) -> dict[str, np.ndarray]:
    return {k: v[mask] for k, v in env.items()}


def _eval_conditional(
    cond_node: ast.AST,
    true_node: ast.AST,
    false_node: ast.AST,
    env: dict[str, np.ndarray],
) -> np.ndarray | np.float64:
    cond = np.asarray(_as_bool(_eval_ast(cond_node, env)), dtype=np.bool_)
    if cond.ndim == 0:
        branch = true_node if bool(cond) else false_node
        return np.asarray(_eval_ast(branch, env), dtype=np.float64)
    out = np.empty(cond.shape, dtype=np.float64)
    if np.any(cond):
        out[cond] = np.asarray(_eval_ast(true_node, _slice_env(env, cond)), dtype=np.float64)
    inv = ~cond
    if np.any(inv):
        out[inv] = np.asarray(_eval_ast(false_node, _slice_env(env, inv)), dtype=np.float64)
    return out


def _eval_ast(node: ast.AST, env: dict[str, np.ndarray]) -> Any:
    if isinstance(node, ast.Expression):
        return _eval_ast(node.body, env)

    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
            raise ValueError(f"Unsupported constant type in formula: {type(node.value).__name__}")
        val = float(node.value)
        if not math.isfinite(val):
            raise ValueError("Formula constant must be finite")
        return np.float64(val)

    if isinstance(node, ast.Name):
        if node.id not in env:
            raise ValueError(f"Unknown identifier in formula: {node.id!r}")
        return env[node.id]

    if isinstance(node, ast.UnaryOp):
        operand = _eval_ast(node.operand, env)
        if isinstance(node.op, ast.UAdd):
            return +np.asarray(operand, dtype=np.float64)
        if isinstance(node.op, ast.USub):
            return -np.asarray(operand, dtype=np.float64)
        if isinstance(node.op, ast.Not):
            return np.logical_not(_as_bool(operand))
        raise ValueError(f"Unsupported unary operator: {type(node.op).__name__}")

    if isinstance(node, ast.BinOp):
        left = np.asarray(_eval_ast(node.left, env), dtype=np.float64)
        right = np.asarray(_eval_ast(node.right, env), dtype=np.float64)
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            return left * right
        if isinstance(node.op, ast.Div):
            if np.any(right == 0.0):
                raise ValueError("Division by zero in formula evaluation")
            return left / right
        if isinstance(node.op, ast.Pow):
            with np.errstate(all="ignore"):
                res = np.power(left, right)
            if not np.all(np.isfinite(res)):
                raise ValueError("Power operation produced NaN or Inf values")
            return res
        raise ValueError(f"Unsupported binary operator: {type(node.op).__name__}")

    if isinstance(node, ast.Compare):
        left = np.asarray(_eval_ast(node.left, env), dtype=np.float64)
        acc: Any = None
        for op, comp_node in zip(node.ops, node.comparators, strict=True):
            right = np.asarray(_eval_ast(comp_node, env), dtype=np.float64)
            if isinstance(op, ast.Lt):
                cur = left < right
            elif isinstance(op, ast.LtE):
                cur = left <= right
            elif isinstance(op, ast.Gt):
                cur = left > right
            elif isinstance(op, ast.GtE):
                cur = left >= right
            elif isinstance(op, ast.Eq):
                cur = left == right
            elif isinstance(op, ast.NotEq):
                cur = left != right
            else:
                raise ValueError(f"Unsupported comparison operator: {type(op).__name__}")
            acc = cur if acc is None else np.logical_and(acc, cur)
            left = right
        return acc

    if isinstance(node, ast.BoolOp):
        if isinstance(node.op, ast.And):
            is_and = True
        elif isinstance(node.op, ast.Or):
            is_and = False
        else:
            raise ValueError(f"Unsupported boolean operator: {type(node.op).__name__}")
        acc = np.asarray(_as_bool(_eval_ast(node.values[0], env)), dtype=np.bool_)
        for v_node in node.values[1:]:
            if acc.ndim == 0:
                if (is_and and not bool(acc)) or (not is_and and bool(acc)):
                    break
                acc = np.asarray(_as_bool(_eval_ast(v_node, env)), dtype=np.bool_)
            else:
                need = acc if is_and else ~acc
                if not np.any(need):
                    break
                sub_val = np.asarray(
                    _as_bool(_eval_ast(v_node, _slice_env(env, need))),
                    dtype=np.bool_,
                )
                acc = acc.copy()
                acc[need] = sub_val
        return acc

    if isinstance(node, ast.IfExp):
        return _eval_conditional(node.test, node.body, node.orelse, env)

    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name):
            raise ValueError("Only direct whitelisted function calls are allowed in formula")
        func_name = node.func.id
        if func_name not in _ALLOWED_FUNCTIONS:
            raise ValueError(f"Disallowed function in formula: {func_name!r}")
        if node.keywords:
            raise ValueError(f"Keyword arguments are not supported for {func_name}()")
        for arg in node.args:
            if isinstance(arg, ast.Starred):
                raise ValueError(f"Starred arguments are not supported for {func_name}()")
        min_a, max_a = _FUNC_ARITY[func_name]
        if len(node.args) < min_a or (max_a is not None and len(node.args) > max_a):
            raise ValueError(f"Invalid argument count for {func_name}(): got {len(node.args)}")

        if func_name == "if_else":
            return _eval_conditional(node.args[0], node.args[1], node.args[2], env)

        eval_args = [np.asarray(_eval_ast(arg, env), dtype=np.float64) for arg in node.args]
        if func_name == "abs":
            return np.abs(eval_args[0])
        if func_name == "min":
            return functools.reduce(np.minimum, eval_args)
        if func_name == "max":
            return functools.reduce(np.maximum, eval_args)
        if func_name == "clip":
            return np.clip(eval_args[0], eval_args[1], eval_args[2])
        if func_name == "round":
            if len(eval_args) == 1:
                return np.round(eval_args[0])
            nd_arr = eval_args[1]
            if nd_arr.ndim != 0 or not float(nd_arr).is_integer():
                raise ValueError("round() second argument must be an integer scalar")
            return np.round(eval_args[0], decimals=int(float(nd_arr)))
        if func_name == "floor":
            return np.floor(eval_args[0])
        if func_name == "ceil":
            return np.ceil(eval_args[0])
        if func_name == "sqrt":
            if np.any(eval_args[0] < 0.0):
                raise ValueError("sqrt() received negative value(s)")
            return np.sqrt(eval_args[0])
        if func_name == "pow":
            with np.errstate(all="ignore"):
                res = np.power(eval_args[0], eval_args[1])
            if not np.all(np.isfinite(res)):
                raise ValueError("pow() produced NaN or Inf values")
            return res
        if func_name == "exp":
            with np.errstate(all="ignore"):
                res = np.exp(eval_args[0])
            if not np.all(np.isfinite(res)):
                raise ValueError("exp() produced NaN or Inf values")
            return res
        if func_name == "log":
            if np.any(eval_args[0] <= 0.0):
                raise ValueError("log() received non-positive value(s)")
            return np.log(eval_args[0])
        if func_name == "sin":
            return np.sin(eval_args[0])
        if func_name == "cos":
            return np.cos(eval_args[0])

    raise ValueError(f"Unsupported syntax element in formula: {type(node).__name__}")


def main() -> int:
    work_in = Path(os.environ.get("PIES_WORK_IN", "/work/in"))
    work_out = Path(os.environ.get("PIES_WORK_OUT", "/work/out"))
    work_out.mkdir(parents=True, exist_ok=True)

    context = json.loads((work_in / "context.json").read_text(encoding="utf-8"))
    params_path = work_in / "parameters.json"
    params = json.loads(params_path.read_text(encoding="utf-8")) if params_path.is_file() else {}

    baseline = context["project_baseline"]
    expected = context["expected_output"]
    resolution = str(expected["resolution"])
    source_mode = str(expected["source_mode"])
    output_csv_id = str(context["output_csv_dataset_id"])
    out_col = expected["columns"][0]
    col_name = str(out_col["name"])
    col_unit = str(out_col["unit"])

    inputs_cfg = params.get("inputs")
    if not isinstance(inputs_cfg, list) or not inputs_cfg:
        raise ValueError("ies.data_generator.formula requires at least 1 item in parameters.inputs")

    expression = str(params.get("expression") or "").strip()
    if not expression:
        raise ValueError("Formula expression cannot be empty")

    refs = context.get("resolved_references") or []
    refs_by_path = {str(r.get("param_path") or ""): r for r in refs if isinstance(r, dict)}
    refs_by_key = {
        (int(r["dataset_id"]), str(r["column"])): r
        for r in refs
        if isinstance(r, dict) and "dataset_id" in r and "column" in r
    }

    series_by_alias: dict[str, np.ndarray] = {}
    expected_len: int | None = None
    first_alias: str | None = None

    for idx, item in enumerate(inputs_cfg):
        if not isinstance(item, dict):
            raise ValueError(f"inputs[{idx}] must be an object")
        alias = str(item.get("alias") or "").strip()
        if not _ALIAS_RE.fullmatch(alias):
            raise ValueError(f"Invalid input alias {alias!r} at inputs[{idx}]")
        if keyword.iskeyword(alias) or alias in ("True", "False", "None"):
            raise ValueError(f"Reserved keyword cannot be used as alias: {alias!r}")
        if alias in _ALLOWED_FUNCTIONS or alias in _BUILTIN_VARS:
            raise ValueError(f"Input alias {alias!r} shadows a built-in variable or function")
        if alias in series_by_alias:
            raise ValueError(f"Duplicate input alias: {alias!r}")

        src = item.get("source")
        if not isinstance(src, dict):
            raise ValueError(f"inputs[{idx}].source must be an object")
        param_path = f"inputs.{idx}.source"
        ref = refs_by_path.get(param_path) or refs_by_key.get(
            (int(src["dataset_id"]), str(src["column"]))
        )
        if ref is None:
            raise ValueError(f"Missing resolved reference for {param_path}")

        arr, csv_res = _read_column(
            _resolve_input_path(work_in, str(ref["input_path"])),
            str(ref["column"]),
        )
        ref_res = str(ref.get("resolution") or csv_res or "").strip()
        if ref_res and ref_res != resolution:
            raise ValueError(
                f"Resolution mismatch for input {alias!r}: {ref_res!r} != target {resolution!r}"
            )
        if expected_len is None:
            expected_len = int(arr.shape[0])
            first_alias = alias
        elif int(arr.shape[0]) != expected_len:
            raise ValueError(
                f"Input column length mismatch: {first_alias!r} has {expected_len} rows, "
                f"{alias!r} has {arr.shape[0]} rows (mixed-length synthesis is not allowed)"
            )
        series_by_alias[alias] = arr

    assert expected_len is not None and expected_len >= 1
    horizon = int(baseline["horizon_point_count"])
    if source_mode == "data_full" and expected_len != horizon:
        raise ValueError(
            f"Expected data_full output of length {horizon}, got input length {expected_len}"
        )

    start_year = int(baseline["start_year"])
    step_hours = float(baseline["step_duration_hours"])
    env = _build_calendar_vars(expected_len, start_year, step_hours)
    env.update(series_by_alias)

    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError as exc:
        raise ValueError(f"Formula syntax error: {exc.msg}") from exc

    raw_result = _eval_ast(tree, env)
    result = np.broadcast_to(np.asarray(raw_result, dtype=np.float64), (expected_len,))
    if not np.all(np.isfinite(result)):
        raise ValueError("Formula evaluation produced NaN or Inf values")

    lines = [
        "# schema: ies.device-data",
        "# schema_version: 1.0.0",
        f"# dataset_id: {output_csv_id}",
        f"# source_mode: {source_mode}",
        f"# resolution: {resolution}",
        f"# unit.{col_name}: {col_unit}",
        f"step,{col_name}",
    ]
    lines.extend(f"{step},{val:.6f}" for step, val in enumerate(result.tolist()))
    (work_out / "output.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
