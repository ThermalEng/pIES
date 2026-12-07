#!/usr/local/bin/python
"""HiGHS 求解适配 executable（固定入口，只接受结构化参数）。

把生成器声明的七项求解参数映射到 highspy 精确版本：真实读 MPS、
真实求解、写声明 solution 文件。不是通用脚本执行器：除 ``--version``
外，只接受位置固定的七参数 ``[MPS,
--solution_file, SOL, --time_limit, 秒, --random_seed, 种子]`` 及可选
尾部结构化参数 ``--acceleration_mode off|on_demand_mutex``、
``--acceleration_file PATH``、``--report_model_columns true|false`` 与 ``--threads N``，其他形状一律拒绝。
只依赖标准库与精确固定的 highspy，不导入 iesplan，不读环境变量，
不访问网络/DB/对象存储。

solution 文件格式 ``HIGHS_SOLUTION_V1``（ResultAdapter 按此解析）： ::

    HIGHS_SOLUTION_V1
    model_status: HighsModelStatus.kOptimal
    has_feasible_solution: true
    objective_value: 2.5
    best_bound: 2.5
    relative_gap: 0.0
    num_columns: 2
    primal:
    0: 1.5
    1: 0.5

退出码：0 表示求解器已执行且声明文件已写出（含不可行等业务状态，
由 ResultAdapter 解释）；2 表示参数形状错误、输入不可读或写出失败等基础设施错误。
"""

from __future__ import annotations

import itertools
import json
import math
import mmap
import os
import re
import resource
import sys
import tempfile
import time
from array import array
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import NamedTuple


def _fail(message: str) -> int:
    sys.stderr.write(f"ies-highs-solver: {message}\n")
    sys.stderr.flush()
    return 2


def _log_stage(
    stage: str,
    event: str,
    *,
    elapsed_seconds: float | None = None,
    status: str | None = None,
) -> None:
    parts = [f"stage={stage}", f"event={event}"]
    if status is not None:
        parts.append(f"status={status}")
    if elapsed_seconds is not None:
        parts.append(f"elapsed_seconds={elapsed_seconds:.6f}")
    sys.stderr.write("ies-highs-solver: " + " ".join(parts) + "\n")
    sys.stderr.flush()


@contextmanager
def _timed_stage(stage: str):
    started = time.monotonic()
    _log_stage(stage, "start")
    status = "ok"
    try:
        yield
    except BaseException:
        status = "error"
        raise
    finally:
        _log_stage(
            stage,
            "end",
            elapsed_seconds=time.monotonic() - started,
            status=status,
        )


def _check_relative_path(value: str, name: str) -> str:
    if not value or value.startswith(("/", "-", "@")):
        raise ValueError(f"{name} 路径形态非法: {value!r}")
    if ".." in value.split("/"):
        raise ValueError(f"{name} 路径越界: {value!r}")
    return value


def _cmd_version() -> int:
    import highspy

    sys.stdout.write(f"{highspy.Highs().version()}\n")
    return 0


_SOLVE_DOMAINS = ("original", "valid_relaxation", "restricted")
_ACCELERATION_MODES = ("off", "on_demand_mutex")
_ACCELERATION_SCHEMA = "ies.solver-acceleration"
_ACCELERATION_SCHEMA_VERSION = "1.0.0"
_MUTEX_CONFLICT_TOLERANCE = 1e-7
_IPM_LP_MIN_COLS = 10_000
_LARGE_MIP_SINGLE_THREAD_COLS = 1_000_000
_FIRST_ORDER_LP_MIN_COLS = 5_000_000
_MAX_STRATEGIC_ENUM_BINARIES = 4
_INTEGER_TOLERANCE = 1e-6
_TIEBREAK_MAX_REL_GAP = 1e-6
_FATHOM_REL_TOL = 1e-7
_FATHOM_ABS_TOL = 1e-6
_SIMPLEX_STRATEGY_PRIMAL = 4
_DEFAULT_MAX_MUTEX_ROUNDS = 5
_DEFAULT_MIN_SOLVE_GUARD_SECONDS = 0.05
_DEFAULT_IO_MARGIN_SECONDS = 0.05
_HIGHS_QUERY_CHUNK = 65_536


def _set_highs_option(handle, key: str, value) -> None:
    """Apply a HiGHS option and raise immediately if HiGHS rejects it."""
    import highspy

    status = handle.setOptionValue(key, value)
    if status != highspy.HighsStatus.kOk:
        raise RuntimeError(f"HiGHS 无法应用选项 {key}={value!r} (status={status})")


def _set_highs_time_limit(handle, budget_seconds: float, *, cumulative: bool = True) -> None:
    """Set HiGHS ``time_limit`` (cumulative ``getRunTime()`` for LP, per-call for MIP)."""
    elapsed = float(handle.getRunTime()) if (cumulative and hasattr(handle, "getRunTime")) else 0.0
    _set_highs_option(handle, "time_limit", elapsed + budget_seconds)


def _set_root_lp_solver(handle, num_col: int) -> str:
    """Keep huge LP roots out of IPX's long basis-construction phase.

    PDLP uses the same original matrix and HiGHS feasibility checks. Its
    incomplete iterates never become feasible solutions or certified bounds.
    Restricted LP polishing still uses IPM after the integer/idle fixes.
    """
    method = "pdlp" if num_col >= _FIRST_ORDER_LP_MIN_COLS else "ipm"
    if method == "pdlp":
        _set_highs_option(handle, "pdlp_d_gap_tol", 1e-9)
    _set_highs_option(handle, "solver", method)
    return method


def remaining_solve_budget(
    deadline: float,
    *,
    min_guard: float,
    io_margin: float,
) -> float | None:
    """Return remaining solve budget before ``deadline - io_margin``, or ``None`` if exhausted."""
    if not (math.isfinite(deadline) and math.isfinite(min_guard) and math.isfinite(io_margin)):
        raise ValueError("deadline, min_guard and io_margin must be finite")
    if min_guard < 0 or io_margin < 0:
        raise ValueError("min_guard and io_margin must be non-negative")
    remaining = deadline - time.monotonic()
    if remaining <= min_guard + io_margin:
        return None
    return remaining - io_margin


def _write_text(sol_path: str, content: str) -> None:
    target = Path(sol_path)
    pending = target.with_name(target.name + ".pending")
    try:
        with pending.open("w", encoding="utf-8") as stream:
            stream.write(content)
        os.replace(pending, target)
    except BaseException:
        pending.unlink(missing_ok=True)
        raise


def _write_solution_v1(
    sol_path: str | None,
    *,
    model_status: object,
    feasible: bool,
    objective: float | None,
    best_bound: float | None,
    relative_gap: float | None,
    primals: Sequence[float],
    solve_domain: str = "original",
    original_model_verified: bool = True,
    subdomain_status: str | None = None,
    subdomain_best_bound: float | None = None,
    subdomain_relative_gap: float | None = None,
    model_num_columns: int | None = None,
) -> None:
    # Internal SOS1 nodes retain their incumbent in _SolveState; only the
    # outer original-domain solve owns a public solution file.
    if sol_path is None:
        return
    target = Path(sol_path)
    pending = target.with_name(target.name + ".pending")
    try:
        with pending.open("w", encoding="utf-8") as stream:
            for line in _iter_solution_v1_lines(
                model_status=model_status,
                feasible=feasible,
                objective=objective,
                best_bound=best_bound,
                relative_gap=relative_gap,
                primals=primals,
                solve_domain=solve_domain,
                original_model_verified=original_model_verified,
                subdomain_status=subdomain_status,
                subdomain_best_bound=subdomain_best_bound,
                subdomain_relative_gap=subdomain_relative_gap,
                model_num_columns=model_num_columns,
            ):
                stream.write(line)
        os.replace(pending, target)
    except BaseException:
        pending.unlink(missing_ok=True)
        raise


def _write_initial_status(sol_path: str | None, num_col: int) -> None:
    if sol_path is None:
        return
    import highspy

    with _timed_stage("initial_status_write"):
        _write_solution_v1(sol_path, model_status=highspy.HighsModelStatus.kNotset,
                           feasible=False, objective=None, best_bound=None, relative_gap=None,
                           primals=(), original_model_verified=False, model_num_columns=num_col)


def _normalize_sense(sense: object) -> str:
    sense_name = str(sense)
    if sense_name in ("minimize", "ObjSense.kMinimize"):
        return "minimize"
    if sense_name in ("maximize", "ObjSense.kMaximize"):
        return "maximize"
    raise ValueError(f"未知优化方向: {sense!r}")


class _SolveState:
    """Tracks best feasible incumbent across accelerated stages and writes ``sol_path``."""

    def __init__(
        self,
        *,
        sense: object = "minimize",
        sol_path: str | None = None,
        model_num_columns: int | None = None,
        retain_primals: bool = False,
    ) -> None:
        self.sense = _normalize_sense(sense)
        self.sol_path = sol_path
        self.model_num_columns = model_num_columns
        self.best_obj: float | None = None
        self.best_is_optimal = False
        self.written = False
        self.retain_primals = retain_primals
        self.best_primals: array | None = None
        self.best_bound: float | None = None

    def record(
        self,
        *,
        objective_value: float,
        primals: Sequence[float],
        model_status: object = "HighsModelStatus.kTimeLimit",
        best_bound: float | None = None,
        relative_gap: float | None = None,
        solve_domain: str = "original",
        original_model_verified: bool = True,
        subdomain_status: str | None = None,
        subdomain_best_bound: float | None = None,
        subdomain_relative_gap: float | None = None,
        sol_path: str | None = None,
    ) -> bool:
        obj = float(objective_value)
        if not math.isfinite(obj):
            raise ValueError(f"目标值非有限: {objective_value!r}")
        is_optimal = str(model_status) == "HighsModelStatus.kOptimal"
        if self.best_obj is not None:
            tol = 1e-7 * max(1.0, abs(self.best_obj))
            if self.sense == "minimize":
                strictly_better = obj < self.best_obj
                same_or_better = obj <= self.best_obj + tol
                better_bound = (
                    best_bound is not None
                    and (self.best_bound is None or best_bound > self.best_bound + tol)
                )
            else:
                strictly_better = obj > self.best_obj
                same_or_better = obj >= self.best_obj - tol
                better_bound = (
                    best_bound is not None
                    and (self.best_bound is None or best_bound < self.best_bound - tol)
                )
            status_upgrade = is_optimal and not self.best_is_optimal and same_or_better
            bound_upgrade = not self.best_is_optimal and same_or_better and better_bound
            if not strictly_better and not status_upgrade and not bound_upgrade:
                return False
        target_path = sol_path if sol_path is not None else self.sol_path
        if target_path is not None:
            _write_solution_v1(
                target_path,
                model_status=str(model_status),
                feasible=True,
                objective=obj,
                best_bound=best_bound,
                relative_gap=relative_gap,
                primals=primals,
                solve_domain=solve_domain,
                original_model_verified=original_model_verified,
                subdomain_status=subdomain_status,
                subdomain_best_bound=subdomain_best_bound,
                subdomain_relative_gap=subdomain_relative_gap,
                model_num_columns=self.model_num_columns,
            )
        self.best_obj = obj
        self.best_bound = best_bound
        if self.retain_primals:
            self.best_primals = array("d", primals)
        if is_optimal:
            self.best_is_optimal = True
        self.written = True
        return True

    def record_from_handle(
        self,
        handle,
        model_status,
        *,
        solve_domain: str = "original",
        original_model_verified: bool = True,
        subdomain_status: str | None = None,
        subdomain_best_bound: float | None = None,
        subdomain_relative_gap: float | None = None,
        sol_path: str | None = None,
    ) -> bool:
        feasible, objective, best_bound, gap, primals = _extract_solution_data(handle, model_status)
        if not feasible or objective is None:
            return False
        return self.record(
            objective_value=objective,
            primals=primals,
            model_status=model_status,
            best_bound=best_bound,
            relative_gap=gap,
            solve_domain=solve_domain,
            original_model_verified=original_model_verified,
            subdomain_status=subdomain_status,
            subdomain_best_bound=subdomain_best_bound,
            subdomain_relative_gap=subdomain_relative_gap,
            sol_path=sol_path,
        )


_SOS_HEADER = re.compile(rb"(?m)^SOS[ \t]*\r?$")


def _has_sos1(mps_path: str) -> bool:
    try:
        source = open(mps_path, "rb")
    except OSError:
        # Feature detection does not own model I/O errors. The real reader
        # reports them within its read_model stage, for native and SOS paths.
        return False
    with source:
        prefix = source.read(256)
        if b"\n* PIES_SOS1\n" in prefix:
            return True
        if not prefix:
            return False
        # The comment is only a fast hint; ordinary third-party MPS files
        # can declare SOS1 without any pIES-specific marker.
        with mmap.mmap(source.fileno(), 0, access=mmap.ACCESS_READ) as mapped:
            return _SOS_HEADER.search(mapped) is not None


def _read_model(handle, mps_path: str) -> tuple[tuple[int, int], ...]:
    """Read the official standard SOS1 tail separately from HiGHS's LP reader.

    HiGHS 1.7 does not parse SOS. Only the small marked tail is parsed here;
    the matrix prefix is copied in bounded chunks, without a Python matrix
    copy or changes to column order. SOS constraints are solved below by
    the exact disjunction x == 0 OR y == 0.
    """
    if not _has_sos1(mps_path):
        _check_highs_ok(handle.readModel(mps_path), "readModel")
        return ()
    with open(mps_path, "rb") as source, tempfile.TemporaryDirectory(prefix="pies-sos1-") as tmp:
        size = source.seek(0, 2)
        window = min(size, 65536)
        while True:
            source.seek(size - window)
            tail = source.read(window)
            match = _SOS_HEADER.search(tail)
            if match is not None:
                offset = size - window + match.start()
                break
            if window == size:
                raise ValueError("PIES_SOS1 标记缺少 SOS 节")
            window = min(size, 2 * window)
        lines = tail[match.end():].lstrip(b"\r\n").splitlines(keepends=True)
        names: list[tuple[str, str]] = []
        members: list[str] = []
        rest_at = len(lines)
        for at, line in enumerate(lines):
            if not line.strip() or line.startswith(b"*"):
                continue
            if line[:1] not in (b" ", b"\t"):
                rest_at = at
                break
            parts = line.split()
            if parts and parts[0] == b"S1":
                if members:
                    if len(members) != 2:
                        raise ValueError("官方 SOS1 须有两个成员")
                    names.append(tuple(members))
                members = []
            elif len(parts) == 2:
                members.append(parts[0].decode("utf-8"))
            else:
                raise ValueError("非法 SOS1 记录")
        if len(members) != 2:
            raise ValueError("官方 SOS1 须有两个成员")
        names.append(tuple(members))
        clean_path = str(Path(tmp) / "linear.mps")
        source.seek(0)
        with open(clean_path, "wb") as clean:
            remaining = offset
            while remaining:
                block = source.read(min(1048576, remaining))
                clean.write(block)
                remaining -= len(block)
            clean.writelines(lines[rest_at:])
        _check_highs_ok(handle.readModel(clean_path), "readModel(SOS1 relaxation)")
    wanted = {name for pair in names for name in pair}
    positions = {}
    # getColByName builds a model-wide hash. HiGHS 1.7 copies that hash into
    # presolve and clears its retained buckets on EVERY row-bound change.
    # Index lookup avoids this quadratic work and stores only SOS members.
    for col in range(int(handle.getNumCol())):
        status, name = handle.getColName(col)
        _check_highs_ok(status, "getColName(SOS1)")
        if name in wanted:
            positions[name] = col
            if len(positions) == len(wanted):
                break
    if wanted - positions.keys():
        raise ValueError("SOS1 引用了未知求解列")
    pairs = []
    for x, y in names:
        if x == y:
            raise ValueError("SOS1 两个成员须不同")
        pairs.append((positions[x], positions[y]))
    return tuple(pairs)


def _resolve_solver_threads(explicit_threads: int | None, *, num_col: int) -> int | None:
    """Resolve HiGHS thread count once before the first ``handle.run()``.

    HiGHS 1.7.2 initializes a process-global thread scheduler on the first solve
    and rejects any later ``threads`` change with ``kError`` (``highspy`` does
    not expose ``resetGlobalScheduler``). Setting the thread budget upfront
    keeps LP/IPM/MIP stages consistent and avoids memory spikes on huge models.
    """
    if explicit_threads is not None:
        return explicit_threads
    if num_col >= _LARGE_MIP_SINGLE_THREAD_COLS:
        return 1
    return None


def _solve_model(
    mps_path: str,
    time_limit: float,
    seed: int,
    *,
    threads: int | None = None,
    initial_solution_path: str | None = None,
):
    """读 MPS 并真实求解，返回 ``(h, model_status)``；失败抛异常。"""
    import highspy

    handle = highspy.Highs()
    with _timed_stage("read_model"):
        if handle.readModel(mps_path) != highspy.HighsStatus.kOk:
            raise RuntimeError(f"MPS 读取失败: {mps_path!r}")
    num_col = int(handle.getNumCol())
    _set_highs_option(handle, "random_seed", seed)
    resolved_threads = _resolve_solver_threads(threads, num_col=num_col)
    if resolved_threads is not None:
        _set_highs_option(handle, "threads", resolved_threads)
    _set_highs_option(handle, "time_limit", time_limit)
    _write_initial_status(initial_solution_path, num_col)
    with _timed_stage("run"):
        if handle.run() == highspy.HighsStatus.kError:
            if initial_solution_path is not None:
                # Only this run's empty initial status has been published.
                Path(initial_solution_path).unlink()
            raise RuntimeError("HiGHS 求解执行错误")
    return handle, handle.getModelStatus()


def _is_strict_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _check_highs_ok(status, action: str) -> None:
    import highspy

    if status not in (highspy.HighsStatus.kOk, highspy.HighsStatus.kWarning):
        raise RuntimeError(f"HiGHS {action} 失败 (status={status})")


def _max_rss_kib() -> int:
    return int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)


class _AccelerationPlan(NamedTuple):
    """Validated structured complementarity and non-mutex integer metadata."""

    pairs: tuple[tuple[int, int, int, int, int], ...]
    pair_families: tuple[int, ...]
    family_names: tuple[str, ...]
    strategic_int_cols: tuple[int, ...]
    step_int_cols: tuple[int, ...]
    has_explicit_int_metadata: bool
    global_continuous_cols: tuple[int, ...] = ()


def _validate_pair_list(
    raw_pairs: object,
    *,
    label: str,
    expected_num_col: int,
    expected_num_row: int,
    seen_bins: set[int],
) -> list[tuple[int, int, int, int, int]]:
    if not isinstance(raw_pairs, list):
        raise ValueError(f"acceleration {label} 须为列表")
    pairs: list[tuple[int, int, int, int, int]] = []
    for idx, entry in enumerate(raw_pairs):
        if not isinstance(entry, (list, tuple)) or len(entry) != 5:
            raise ValueError(f"{label}[{idx}] 须为 5 元组")
        if not all(_is_strict_int(v) for v in entry):
            raise ValueError(f"{label}[{idx}] 元素须为整数")
        bin_col, x_col, y_col, row_x, row_y = (int(v) for v in entry)
        if not (
            0 <= bin_col < expected_num_col
            and 0 <= x_col < expected_num_col
            and 0 <= y_col < expected_num_col
        ):
            raise ValueError(f"{label}[{idx}] 列索引越界")
        if not (0 <= row_x < expected_num_row and 0 <= row_y < expected_num_row):
            raise ValueError(f"{label}[{idx}] 行索引越界")
        if len({bin_col, x_col, y_col}) != 3 or row_x == row_y:
            raise ValueError(f"{label}[{idx}] 存在重复列或行索引")
        if bin_col in seen_bins:
            raise ValueError(f"{label} 存在重复 bin_col={bin_col}")
        seen_bins.add(bin_col)
        pairs.append((bin_col, x_col, y_col, row_x, row_y))
    return pairs


def _load_structured_acceleration(
    path: str,
    *,
    expected_num_col: int,
    expected_num_row: int,
) -> _AccelerationPlan:
    """Load and validate ``input/acceleration.json`` (families + non-mutex integers)."""
    with open(path, encoding="utf-8") as stream:
        doc = json.load(stream)
    if not isinstance(doc, Mapping):
        raise ValueError("acceleration 元数据顶层须为 JSON 对象")
    if doc.get("schema") != _ACCELERATION_SCHEMA:
        raise ValueError(f"非法 acceleration schema: {doc.get('schema')!r}")
    if doc.get("schema_version") != _ACCELERATION_SCHEMA_VERSION:
        raise ValueError(f"非法 acceleration schema_version: {doc.get('schema_version')!r}")
    num_columns = doc.get("num_columns")
    num_rows = doc.get("num_rows")
    if not _is_strict_int(num_columns) or num_columns != expected_num_col:
        raise ValueError(
            f"acceleration num_columns={num_columns!r} 与模型列数 {expected_num_col} 不一致"
        )
    if not _is_strict_int(num_rows) or num_rows != expected_num_row:
        raise ValueError(
            f"acceleration num_rows={num_rows!r} 与模型行数 {expected_num_row} 不一致"
        )

    # Always validate technical_mutex_pairs for schema integrity.
    tech_seen: set[int] = set()
    tech_pairs = _validate_pair_list(
        doc.get("technical_mutex_pairs"),
        label="technical_mutex_pairs",
        expected_num_col=expected_num_col,
        expected_num_row=expected_num_row,
        seen_bins=tech_seen,
    )

    pairs: list[tuple[int, int, int, int, int]] = []
    pair_families: list[int] = []
    family_names: list[str] = []

    raw_families = doc.get("complementarity_families")
    if raw_families is not None:
        if not isinstance(raw_families, list):
            raise ValueError("acceleration complementarity_families 须为列表")
        seen_bins: set[int] = set()
        for f_idx, fam in enumerate(raw_families):
            if not isinstance(fam, Mapping):
                raise ValueError(f"complementarity_families[{f_idx}] 须为对象")
            fid = fam.get("family_id")
            if not isinstance(fid, str) or not fid:
                raise ValueError(f"complementarity_families[{f_idx}].family_id 非法")
            fam_pairs = _validate_pair_list(
                fam.get("pairs"),
                label=f"complementarity_families[{f_idx}].pairs",
                expected_num_col=expected_num_col,
                expected_num_row=expected_num_row,
                seen_bins=seen_bins,
            )
            if not fam_pairs:
                continue
            fam_ordinal = len(family_names)
            family_names.append(fid)
            for pair in fam_pairs:
                pairs.append(pair)
                pair_families.append(fam_ordinal)
    elif tech_pairs:
        family_names.append("technical")
        for pair in tech_pairs:
            pairs.append(pair)
            pair_families.append(0)

    strategic_cols: list[int] = []
    step_cols: list[int] = []
    has_explicit_int = "non_mutex_integer_cols" in doc
    if has_explicit_int:
        raw_ints = doc["non_mutex_integer_cols"]
        if not isinstance(raw_ints, Mapping):
            raise ValueError("acceleration non_mutex_integer_cols 须为对象")
        seen_ints: set[int] = set()
        for bucket_name, target in (("strategic", strategic_cols), ("step", step_cols)):
            raw_list = raw_ints.get(bucket_name, [])
            if not isinstance(raw_list, list):
                raise ValueError(f"non_mutex_integer_cols.{bucket_name} 须为列表")
            for idx, col in enumerate(raw_list):
                if not _is_strict_int(col) or not (0 <= col < expected_num_col):
                    raise ValueError(f"non_mutex_integer_cols.{bucket_name}[{idx}] 越界: {col!r}")
                c_int = int(col)
                if c_int in seen_ints:
                    raise ValueError(f"non_mutex_integer_cols 存在重复列: {c_int}")
                seen_ints.add(c_int)
                target.append(c_int)

    globals_raw = doc.get("global_continuous_cols", [])
    if (not isinstance(globals_raw, list)
            or any(not _is_strict_int(col) or not 0 <= col < expected_num_col
                   for col in globals_raw)
            or len(set(globals_raw)) != len(globals_raw)):
        raise ValueError("acceleration global_continuous_cols 须为不重复的合法列索引数组")
    return _AccelerationPlan(
        pairs=tuple(pairs),
        pair_families=tuple(pair_families),
        family_names=tuple(family_names),
        strategic_int_cols=tuple(sorted(strategic_cols)),
        step_int_cols=tuple(sorted(step_cols)),
        has_explicit_int_metadata=has_explicit_int,
        global_continuous_cols=tuple(sorted(globals_raw)),
    )


def _load_acceleration_metadata(
    path: str,
    *,
    expected_num_col: int,
    expected_num_row: int,
) -> tuple[tuple[int, int, int, int, int], ...]:
    """Load and validate ``input/acceleration.json`` complementarity pairs."""
    return _load_structured_acceleration(
        path,
        expected_num_col=expected_num_col,
        expected_num_row=expected_num_row,
    ).pairs


def _snapshot_mutex_row_bounds(
    handle,
    pairs: Sequence[tuple[int, int, int, int, int]],
) -> dict[int, tuple[float, float]]:
    """Snapshot original bounds for mutex rows using targeted ``getRows`` (zero ``getLp`` copy)."""
    if not pairs:
        return {}
    unique_rows = sorted({r for _b, _x, _y, rx, ry in pairs for r in (rx, ry)})
    row_bounds: dict[int, tuple[float, float]] = {}
    for start in range(0, len(unique_rows), _HIGHS_QUERY_CHUNK):
        chunk = unique_rows[start : start + _HIGHS_QUERY_CHUNK]
        status, _num, row_lower, row_upper, _nnz = handle.getRows(len(chunk), chunk)
        _check_highs_ok(status, "getRows(snapshot)")
        for idx, r in enumerate(chunk):
            row_bounds[r] = (float(row_lower[idx]), float(row_upper[idx]))
    return row_bounds


def _relax_mutex_pairs_in_place(
    handle,
    pairs: Sequence[tuple[int, int, int, int, int]],
    row_bounds: Mapping[int, tuple[float, float]],
) -> None:
    import highspy

    n = len(pairs)
    if n == 0:
        return
    bin_cols = [p[0] for p in pairs]
    _check_highs_ok(
        handle.changeColsIntegrality(n, bin_cols, [highspy.HighsVarType.kContinuous] * n),
        "changeColsIntegrality(relax)",
    )
    zeros = [0.0] * n
    _check_highs_ok(
        handle.changeColsBounds(n, bin_cols, zeros, zeros),
        "changeColsBounds(relax)",
    )
    for pair in pairs:
        for row in pair[3:5]:
            _check_highs_ok(handle.changeRowBounds(row, row_bounds[row][0], math.inf),
                            "changeRowBounds(relax)")


def _restore_mutex_pairs_in_place(
    handle,
    pairs: Sequence[tuple[int, int, int, int, int]],
    indices: Sequence[int],
    row_bounds: Mapping[int, tuple[float, float]],
) -> None:
    import highspy

    n = len(indices)
    if n == 0:
        return
    bin_cols = [pairs[idx][0] for idx in indices]
    _check_highs_ok(
        handle.changeColsIntegrality(n, bin_cols, [highspy.HighsVarType.kInteger] * n),
        "changeColsIntegrality(restore)",
    )
    _check_highs_ok(
        handle.changeColsBounds(n, bin_cols, [0.0] * n, [1.0] * n),
        "changeColsBounds(restore)",
    )
    for idx in indices:
        for row in pairs[idx][3:5]:
            _check_highs_ok(handle.changeRowBounds(row, *row_bounds[row]),
                            "changeRowBounds(restore)")


def _verify_relaxed_mutex_pairs(
    handle,
    reconstructed: Sequence[float],
    pairs: Sequence[tuple[int, int, int, int, int]],
    relaxed_indices: Sequence[int],
    row_bounds: Mapping[int, tuple[float, float]],
    *,
    tol: float = _MUTEX_CONFLICT_TOLERANCE,
) -> bool:
    """Verify reconstructed binaries and original row bounds using targeted ``getRowsEntries``."""
    if not relaxed_indices:
        return True
    target_rows_set: set[int] = set()
    for idx in relaxed_indices:
        bin_col, x_col, y_col, row_x, row_y = pairs[idx]
        b_val = float(reconstructed[bin_col])
        x_val = float(reconstructed[x_col])
        y_val = float(reconstructed[y_col])
        if not (math.isfinite(b_val) and math.isfinite(x_val) and math.isfinite(y_val)):
            return False
        if b_val not in (0.0, 1.0):
            return False
        if x_val > tol and y_val > tol:
            return False
        target_rows_set.add(row_x)
        target_rows_set.add(row_y)

    sorted_rows = sorted(target_rows_set)
    for start in range(0, len(sorted_rows), _HIGHS_QUERY_CHUNK):
        chunk = sorted_rows[start : start + _HIGHS_QUERY_CHUNK]
        status, starts, col_indices, values = handle.getRowsEntries(len(chunk), chunk)
        _check_highs_ok(status, "getRowsEntries(verify)")
        total_nz = len(col_indices)
        chunk_len = len(chunk)
        for i, r in enumerate(chunk):
            begin = int(starts[i])
            end = int(starts[i + 1]) if i + 1 < chunk_len else total_nz
            terms: list[float] = []
            scale_terms: list[float] = []
            for pos in range(begin, end):
                val = float(reconstructed[int(col_indices[pos])])
                if not math.isfinite(val):
                    return False
                prod = float(values[pos]) * val
                terms.append(prod)
                scale_terms.append(abs(prod))
            act = math.fsum(terms)
            if not math.isfinite(act):
                return False
            lo, hi = row_bounds[r]
            row_scale = math.fsum(scale_terms)
            if lo > -math.inf and act < lo - (tol + 1e-12 * max(row_scale, abs(lo))):
                return False
            if hi < math.inf and act > hi + (tol + 1e-12 * max(row_scale, abs(hi))):
                return False
    return True


def _reconstruct_mutex_primals(
    primals: Sequence[float],
    pairs: Sequence[tuple[int, int, int, int, int]],
    relaxed_indices: Sequence[int],
    tol: float,
) -> array:
    reconstructed = array("d", (float(v) for v in primals))
    for idx in relaxed_indices:
        bin_col, x_col, _y_col, _row_x, _row_y = pairs[idx]
        reconstructed[bin_col] = 1.0 if reconstructed[x_col] > tol else 0.0
    return reconstructed


def _prepare_mip_run(
    handle,
    *,
    num_col: int,
    explicit_threads: int | None,
    incumbent_primals: Sequence[float] | None = None,
    relaxed_bin_cols: Sequence[int] = (),
) -> None:
    """Release LP solver working buffers, clamp MIP threads on huge models, and inject warm start."""
    import highspy

    _check_highs_ok(handle.clearSolver(), "clearSolver(pre-mip)")
    # Thread count is fixed once upfront by _resolve_solver_threads before the
    # first handle.run(); never mutate `threads` mid-process in HiGHS 1.7.2.
    if incumbent_primals is not None and len(incumbent_primals) == num_col:
        warm = list(incumbent_primals)
        for col in relaxed_bin_cols:
            warm[col] = 0.0
        sol = highspy.HighsSolution()
        sol.col_value = warm
        status = handle.setSolution(sol)
        _log_stage(
            "mip_warmstart",
            "applied",
            status=f"status={status},rss_kib={_max_rss_kib()}",
        )


def _run_lp_polish_incumbent(
    handle,
    *,
    num_col: int,
    primals: Sequence[float] | None,
    pairs: Sequence[tuple[int, int, int, int, int]],
    active_pair_indices: Sequence[int],
    relaxed_indices: Sequence[int],
    non_mutex_int_cols: Sequence[int],
    non_mutex_bounds: Mapping[int, tuple[float, float]],
    row_bounds: Mapping[int, tuple[float, float]],
    budget: float,
    tol: float,
    zero_cols: Sequence[int] = (),
) -> tuple[float, array] | None:
    """Project LP primal onto active binaries/ints and solve one fast restricted LP for an incumbent."""
    import highspy

    fix_cols: list[int] = []
    fix_vals: list[float] = []
    orig_lo: list[float] = []
    orig_hi: list[float] = []
    orig_integrality = []
    seen: set[int] = set()

    for idx in active_pair_indices:
        bin_col, x_col, y_col, _rx, _ry = pairs[idx]
        if bin_col in seen:
            continue
        seen.add(bin_col)
        z_val = (1.0 if primals is not None and float(primals[x_col]) >= float(primals[y_col])
                 else 0.0)
        fix_cols.append(bin_col)
        fix_vals.append(z_val)
        orig_lo.append(0.0)
        orig_hi.append(1.0)
        orig_integrality.append(highspy.HighsVarType.kInteger)

    for col in non_mutex_int_cols:
        if col in seen:
            continue
        seen.add(col)
        lo, hi = non_mutex_bounds[col]
        rounded = float(round(float(primals[col]))) if primals is not None else 0.0
        if math.isfinite(lo):
            rounded = max(rounded, math.ceil(lo - 1e-9))
        if math.isfinite(hi):
            rounded = min(rounded, math.floor(hi + 1e-9))
        fix_cols.append(col)
        fix_vals.append(rounded)
        orig_lo.append(lo)
        orig_hi.append(hi)
        orig_integrality.append(highspy.HighsVarType.kInteger)

    zero_bounds = _fetch_col_bounds(handle, zero_cols)
    for col in zero_cols:
        if col in seen:
            continue
        lo, hi = zero_bounds[col]
        if not lo <= 0.0 <= hi:
            return None
        seen.add(col)
        fix_cols.append(col)
        fix_vals.append(0.0)
        orig_lo.append(lo)
        orig_hi.append(hi)
        orig_integrality.append(highspy.HighsVarType.kContinuous)

    if not fix_cols or budget <= 0.0:
        return None

    n = len(fix_cols)
    started = time.monotonic()
    polish_obj: float | None = None
    polish_primals: array | None = None
    use_ipm = num_col >= _IPM_LP_MIN_COLS
    try:
        _check_highs_ok(
            handle.changeColsIntegrality(n, fix_cols, [highspy.HighsVarType.kContinuous] * n),
            "changeColsIntegrality(polish)",
        )
        _check_highs_ok(
            handle.changeColsBounds(n, fix_cols, fix_vals, fix_vals),
            "changeColsBounds(polish)",
        )
        if use_ipm:
            _set_highs_option(handle, "solver", "ipm")
        _set_highs_time_limit(handle, budget, cumulative=False)
        if handle.run() != highspy.HighsStatus.kError:
            st = handle.getModelStatus()
            feasible, obj, _bb, _gap, cand_primals = _extract_solution_data(handle, st)
            if feasible and obj is not None and len(cand_primals) == num_col:
                conf = [
                    idx
                    for idx in relaxed_indices
                    if float(cand_primals[pairs[idx][1]]) > tol
                    and float(cand_primals[pairs[idx][2]]) > tol
                ]
                if not conf:
                    reconstructed = _reconstruct_mutex_primals(cand_primals, pairs, relaxed_indices, tol)
                    if _verify_relaxed_mutex_pairs(
                        handle, reconstructed, pairs, relaxed_indices, row_bounds, tol=tol
                    ):
                        polish_obj = float(obj)
                        polish_primals = reconstructed
    finally:
        if use_ipm:
            _set_highs_option(handle, "solver", "choose")
        _check_highs_ok(
            handle.changeColsBounds(n, fix_cols, orig_lo, orig_hi),
            "changeColsBounds(polish_restore)",
        )
        _check_highs_ok(
            handle.changeColsIntegrality(n, fix_cols, orig_integrality),
            "changeColsIntegrality(polish_restore)",
        )
        # The restricted LP basis must not suppress presolve of the restored
        # full domain (in particular before PDLP, which cannot use free rows).
        _check_highs_ok(handle.clearSolver(), "clearSolver(polish_restore)")

    elapsed = time.monotonic() - started
    _log_stage(
        "lp_polish",
        "end",
        elapsed_seconds=elapsed,
        status=(
            f"fixed={n},feasible={polish_primals is not None},"
            f"obj={polish_obj if polish_obj is not None else 'none'},rss_kib={_max_rss_kib()}"
        ),
    )
    if polish_obj is not None and polish_primals is not None:
        return polish_obj, polish_primals
    return None


def _run_original_fallback(
    handle,
    sol_path: str | None,
    deadline: float,
    acceleration_mode: str,
    pairs: Sequence[tuple[int, int, int, int, int]],
    relaxed_indices: Sequence[int],
    row_bounds: Mapping[int, tuple[float, float]],
    state: _SolveState,
    *,
    round_count: int,
    min_guard: float,
    io_margin: float,
    reason: str | None = None,
    explicit_threads: int | None = None,
    incumbent_primals: Sequence[float] | None = None,
    write_terminal_on_empty: bool = True,
):
    import highspy

    _restore_mutex_pairs_in_place(handle, pairs, relaxed_indices, row_bounds)
    restored_total = len(pairs)
    fallback_budget = remaining_solve_budget(deadline, min_guard=min_guard, io_margin=io_margin)
    if fallback_budget is None:
        status_parts = f"requested={acceleration_mode},applied=none,reason=budget_exhausted"
        if reason is not None:
            status_parts = f"{status_parts},trigger={reason}"
        _log_stage(
            "acceleration",
            "fallback",
            status=f"{status_parts},rounds={round_count},restored={restored_total},rss_kib={_max_rss_kib()}",
        )
        if write_terminal_on_empty and not state.written and sol_path is not None:
            _write_solution_v1(
                sol_path,
                model_status=highspy.HighsModelStatus.kTimeLimit,
                feasible=False,
                objective=None,
                best_bound=None,
                relative_gap=None,
                primals=(),
                solve_domain="valid_relaxation",
                original_model_verified=True,
                model_num_columns=state.model_num_columns,
            )
        return highspy.HighsModelStatus.kTimeLimit

    status_parts = f"requested={acceleration_mode},applied=none"
    if reason is not None:
        status_parts = f"{status_parts},reason={reason}"
    _log_stage(
        "acceleration",
        "fallback",
        status=f"{status_parts},rounds={round_count},restored={restored_total},rss_kib={_max_rss_kib()}",
    )
    num_col = int(handle.getNumCol())
    _prepare_mip_run(
        handle,
        num_col=num_col,
        explicit_threads=explicit_threads,
        incumbent_primals=incumbent_primals,
    )
    _set_highs_time_limit(handle, fallback_budget, cumulative=False)
    with _timed_stage("run"):
        if handle.run() == highspy.HighsStatus.kError:
            raise RuntimeError("HiGHS 原模型回退求解执行错误")
    fallback_status = handle.getModelStatus()
    state.record_from_handle(
        handle,
        fallback_status,
        solve_domain="original",
        original_model_verified=True,
        sol_path=sol_path,
    )
    if write_terminal_on_empty and not state.written and sol_path is not None:
        _write_unrecorded_terminal_solution(
            handle,
            fallback_status,
            sol_path,
            solve_domain="original",
            model_num_columns=state.model_num_columns,
        )
    return fallback_status


def _resolve_degenerate_lp_conflicts(
    handle,
    pairs: Sequence[tuple[int, int, int, int, int]],
    relaxed_indices: Sequence[int],
    conf_before: Sequence[int],
    row_bounds: Mapping[int, tuple[float, float]],
    *,
    sense: str,
    z_star: float,
    deadline: float,
    min_guard: float,
    io_margin: float,
    tol: float,
    sol_path: str,
    state: _SolveState,
    round_idx: int,
    round_elapsed: float,
    acceleration_mode: str,
    restored_count: int,
    tiebreak_time_limit: float | None = None,
):
    """Break zero-cost degenerate optimal LP conflicts with warm Primal Simplex (zero ``getLp``)."""
    import highspy

    basis = handle.getBasis()
    if not bool(getattr(basis, "valid", False)):
        return None
    raw_tiebreak_budget = remaining_solve_budget(deadline, min_guard=min_guard, io_margin=io_margin)
    if raw_tiebreak_budget is None:
        return None
    tiebreak_budget = (
        min(raw_tiebreak_budget, tiebreak_time_limit)
        if tiebreak_time_limit is not None
        else raw_tiebreak_budget * 0.65
    )

    num_col = int(handle.getNumCol())
    tie_cols_set: set[int] = set()
    for idx in relaxed_indices:
        tie_cols_set.add(pairs[idx][1])
        tie_cols_set.add(pairs[idx][2])
    tie_cols = sorted(tie_cols_set)
    if not tie_cols:
        return None

    orig_tie_costs: list[float] = []
    max_abs_cost = 0.0
    for start in range(0, len(tie_cols), _HIGHS_QUERY_CHUNK):
        chunk = tie_cols[start : start + _HIGHS_QUERY_CHUNK]
        st, _n, col_cost, _lo, _hi, _nnz = handle.getCols(len(chunk), chunk)
        _check_highs_ok(st, "getCols(tiebreak)")
        for val in col_cost:
            fval = float(val)
            orig_tie_costs.append(fval)
            aval = abs(fval)
            if aval > max_abs_cost:
                max_abs_cost = aval

    eps = max(1e-10, min(1e-8, 1e-6 * max_abs_cost)) if max_abs_cost > 0.0 else 1e-8
    sign = 1.0 if sense == "minimize" else -1.0
    tie_costs = [c + sign * eps for c in orig_tie_costs]

    opt_status, raw_strategy = handle.getOptionValue("simplex_strategy")
    orig_strategy = int(raw_strategy) if opt_status == highspy.HighsStatus.kOk else 1
    dual_tol_status, raw_dual_tol = handle.getOptionValue("dual_feasibility_tolerance")
    orig_dual_tol = float(raw_dual_tol) if dual_tol_status == highspy.HighsStatus.kOk else 1e-7
    tie_dual_tol = min(orig_dual_tol, max(1e-10, 0.05 * eps))

    primals: list[float] | None = None
    perturbed_obj: float | None = None
    tie_started = time.monotonic()
    try:
        _check_highs_ok(
            handle.changeColsCost(len(tie_cols), tie_cols, tie_costs),
            "changeColsCost(tiebreak)",
        )
        _set_highs_option(handle, "presolve", "off")
        _set_highs_option(handle, "solver", "simplex")
        _set_highs_option(handle, "simplex_strategy", _SIMPLEX_STRATEGY_PRIMAL)
        _set_highs_option(handle, "dual_feasibility_tolerance", tie_dual_tol)
        _set_highs_time_limit(handle, tiebreak_budget)
        if handle.run() == highspy.HighsStatus.kError:
            raise RuntimeError("HiGHS Primal Simplex 消退化精修错误")
        sol = handle.getSolution()
        if sol.value_valid and len(sol.col_value) == num_col:
            primals = list(sol.col_value)
            perturbed_obj = float(handle.getObjectiveValue())
    finally:
        _check_highs_ok(
            handle.changeColsCost(len(tie_cols), tie_cols, orig_tie_costs),
            "changeColsCost(restore)",
        )
        _set_highs_option(handle, "dual_feasibility_tolerance", orig_dual_tol)
        _set_highs_option(handle, "simplex_strategy", orig_strategy)
        _set_highs_option(handle, "solver", "choose")
        _set_highs_option(handle, "presolve", "choose")
    tie_elapsed = time.monotonic() - tie_started

    if primals is None or perturbed_obj is None or not math.isfinite(perturbed_obj):
        _log_stage(
            "mutex_tiebreak",
            "end",
            elapsed_seconds=tie_elapsed,
            status=f"conflicts_before={len(conf_before)},conflicts_after={len(conf_before)},rel_gap=none",
        )
        return None

    # Exact objective recovery without copying the full cost vector:
    # perturbed_obj = true_obj + sign * eps * sum(primals[c] for c in tie_cols).
    tie_sum = math.fsum(float(primals[c]) for c in tie_cols)
    true_obj = perturbed_obj - sign * eps * tie_sum
    if sense == "minimize":
        rel_gap = max(0.0, true_obj - z_star) / max(1.0, abs(true_obj))
        dual_bound = min(z_star, true_obj)
    else:
        rel_gap = max(0.0, z_star - true_obj) / max(1.0, abs(true_obj))
        dual_bound = max(z_star, true_obj)

    conf_after = [
        idx
        for idx in relaxed_indices
        if float(primals[pairs[idx][1]]) > tol and float(primals[pairs[idx][2]]) > tol
    ]
    _log_stage(
        "mutex_tiebreak",
        "end",
        elapsed_seconds=tie_elapsed,
        status=(
            f"conflicts_before={len(conf_before)},conflicts_after={len(conf_after)},"
            f"rel_gap={rel_gap:.3e},rss_kib={_max_rss_kib()}"
        ),
    )

    if rel_gap > _TIEBREAK_MAX_REL_GAP:
        return None
    if len(conf_after) == 0:
        reconstructed = _reconstruct_mutex_primals(primals, pairs, relaxed_indices, tol)
        verified = _verify_relaxed_mutex_pairs(
            handle, reconstructed, pairs, relaxed_indices, row_bounds, tol=tol
        )
        if verified:
            _log_stage(
                "mutex_round",
                "end",
                elapsed_seconds=round_elapsed,
                status=f"round={round_idx},conflicts=0,added=0,rss_kib={_max_rss_kib()}",
            )
            state.record(
                objective_value=true_obj,
                primals=reconstructed,
                model_status=highspy.HighsModelStatus.kOptimal,
                best_bound=dual_bound,
                relative_gap=rel_gap,
                solve_domain="valid_relaxation",
                original_model_verified=True,
                sol_path=sol_path,
            )
            _log_stage(
                "acceleration",
                "applied",
                status=(
                    f"requested={acceleration_mode},applied=on_demand_mutex,"
                    f"pairs={len(pairs)},rounds={round_idx + 1},restored={restored_count}"
                ),
            )
            return ("resolved", highspy.HighsModelStatus.kOptimal)
        return None
    if len(conf_after) < len(conf_before):
        return ("reduced", conf_after)
    return None


def _run_on_demand_mutex_recovery(
    handle,
    sol_path: str | None,
    deadline: float,
    acceleration_mode: str,
    pairs: Sequence[tuple[int, int, int, int, int]],
    row_bounds: Mapping[int, tuple[float, float]],
    state: _SolveState,
    *,
    min_guard: float,
    io_margin: float,
    max_rounds: int,
    pair_families: Sequence[int] | None = None,
    family_names: Sequence[str] | None = None,
    has_non_mutex_int: bool | None = None,
    non_mutex_int_cols: Sequence[int] = (),
    non_mutex_bounds: Mapping[int, tuple[float, float]] | None = None,
    explicit_threads: int | None = None,
    initial_incumbent: Sequence[float] | None = None,
    write_terminal_on_empty: bool = True,
    cutoff_bound: float | None = None,
    out_domain: list[str] | None = None,
    out_pruned_bound: list[float] | None = None,
):
    import highspy

    total_pairs = len(pairs)
    relaxed_indices = list(range(total_pairs))
    restored_count = 0
    prev_conflicts: int | None = None
    last_status = highspy.HighsModelStatus.kTimeLimit
    tol = _MUTEX_CONFLICT_TOLERANCE
    num_col = int(handle.getNumCol())

    if pair_families is not None and len(pair_families) == total_pairs:
        fam_of = tuple(pair_families)
        num_families = (max(fam_of) + 1) if fam_of else 0
    else:
        fam_of = (0,) * total_pairs
        num_families = 1 if total_pairs else 0
    fam_totals = [0] * num_families
    fam_restored = [0] * num_families
    for f in fam_of:
        fam_totals[f] += 1

    _relax_mutex_pairs_in_place(handle, pairs, row_bounds)
    if has_non_mutex_int is None:
        # Legacy callers (tests without non_mutex_integer_cols metadata) fall back once.
        lp_meta = handle.getLp()
        has_non_mutex_int = any(t == highspy.HighsVarType.kInteger for t in lp_meta.integrality_)
        del lp_meta

    best_incumbent_primals: array | None = (
        array("d", initial_incumbent) if initial_incumbent is not None else None
    )
    root_dual_bound: float | None = None

    for round_idx in range(max_rounds):
        solve_budget = remaining_solve_budget(deadline, min_guard=min_guard, io_margin=io_margin)
        if solve_budget is None:
            _log_stage("run", "skipped", status="budget_exhausted")
            break
        is_pure_lp_round = restored_count == 0 and not has_non_mutex_int
        use_ipm = is_pure_lp_round and num_col >= _IPM_LP_MIN_COLS
        if not is_pure_lp_round:
            _prepare_mip_run(
                handle,
                num_col=num_col,
                explicit_threads=explicit_threads,
                incumbent_primals=best_incumbent_primals,
                relaxed_bin_cols=[pairs[idx][0] for idx in relaxed_indices],
            )
        _set_highs_time_limit(handle, solve_budget, cumulative=is_pure_lp_round)
        round_started = time.monotonic()
        if use_ipm:
            _set_root_lp_solver(handle, num_col)
        try:
            if handle.run() == highspy.HighsStatus.kError:
                raise RuntimeError("HiGHS 求解执行错误")
            round_elapsed = time.monotonic() - round_started
            # HiGHS 1.7.2 在无解后重置 solver="choose" 会将 model_status 清为 kNotset，需先读取状态与解
            model_status = handle.getModelStatus()
            feasible, objective, best_bound, gap, primals = _extract_solution_data(handle, model_status)
        finally:
            if use_ipm:
                _set_highs_option(handle, "solver", "choose")
        last_status = model_status

        if model_status == highspy.HighsModelStatus.kInfeasible:
            _log_stage(
                "mutex_round",
                "end",
                elapsed_seconds=round_elapsed,
                status=f"round={round_idx},conflicts=0,added=0,rss_kib={_max_rss_kib()}",
            )
            if write_terminal_on_empty and sol_path is not None:
                _write_solution(
                    handle,
                    model_status,
                    sol_path,
                    solve_domain="valid_relaxation",
                    original_model_verified=True,
                    model_num_columns=state.model_num_columns,
                )
            return last_status

        if model_status in (
            highspy.HighsModelStatus.kUnbounded,
            highspy.HighsModelStatus.kUnboundedOrInfeasible,
        ):
            _log_stage(
                "mutex_round",
                "end",
                elapsed_seconds=round_elapsed,
                status=(
                    f"round={round_idx},conflicts=0,"
                    f"added={len(relaxed_indices)},rss_kib={_max_rss_kib()}"
                ),
            )
            if out_domain is not None:
                out_domain.append("original")
            return _run_original_fallback(
                handle,
                sol_path,
                deadline,
                acceleration_mode,
                pairs,
                relaxed_indices,
                row_bounds,
                state,
                round_count=round_idx + 1,
                min_guard=min_guard,
                io_margin=io_margin,
                reason="relaxation_unbounded",
                explicit_threads=explicit_threads,
                incumbent_primals=best_incumbent_primals,
                write_terminal_on_empty=write_terminal_on_empty,
            )
        if not feasible:
            _log_stage(
                "mutex_round",
                "end",
                elapsed_seconds=round_elapsed,
                status=f"round={round_idx},conflicts=0,added=0,rss_kib={_max_rss_kib()}",
            )
            break

        if round_idx == 0 and is_pure_lp_round and model_status == highspy.HighsModelStatus.kOptimal:
            root_dual_bound = float(objective) if objective is not None else None
            # Branch-and-bound fathoming: if this branch's valid LP relaxation bound is
            # already no better than an incumbent from an earlier branch, prune immediately.
            if cutoff_bound is not None and root_dual_bound is not None:
                cutoff_tol = _FATHOM_REL_TOL * max(1.0, abs(cutoff_bound))
                fathomed = (
                    (state.sense == "minimize" and root_dual_bound >= cutoff_bound - cutoff_tol)
                    or (state.sense == "maximize" and root_dual_bound <= cutoff_bound + cutoff_tol)
                )
                if fathomed:
                    _log_stage(
                        "mutex_round",
                        "end",
                        elapsed_seconds=round_elapsed,
                        status=(
                            f"round={round_idx},pruned_by_bound=true,"
                            f"bound={root_dual_bound},cutoff={cutoff_bound},rss_kib={_max_rss_kib()}"
                        ),
                    )
                    if out_pruned_bound is not None:
                        out_pruned_bound.append(root_dual_bound)
                    return highspy.HighsModelStatus.kOptimal

        # Always check ALL remaining relaxed pairs across ALL families.
        conflicting = [
            idx
            for idx in relaxed_indices
            if float(primals[pairs[idx][1]]) > tol and float(primals[pairs[idx][2]]) > tol
        ]
        conflicts = len(conflicting)

        if conflicts > 0 and is_pure_lp_round and model_status == highspy.HighsModelStatus.kOptimal:
            assert objective is not None
            tie_outcome = _resolve_degenerate_lp_conflicts(
                handle,
                pairs,
                relaxed_indices,
                conflicting,
                row_bounds,
                sense=state.sense,
                z_star=float(objective),
                deadline=deadline,
                min_guard=min_guard,
                io_margin=io_margin,
                tol=tol,
                sol_path=sol_path,
                state=state,
                round_idx=round_idx,
                round_elapsed=round_elapsed,
                acceleration_mode=acceleration_mode,
                restored_count=restored_count,
            )
            if tie_outcome is not None:
                outcome_kind, outcome_payload = tie_outcome
                if outcome_kind == "resolved":
                    return outcome_payload
                if outcome_kind == "reduced":
                    conflicting = outcome_payload
                    conflicts = len(conflicting)

        if conflicts == 0:
            _log_stage(
                "mutex_round",
                "end",
                elapsed_seconds=round_elapsed,
                status=f"round={round_idx},conflicts=0,added=0,rss_kib={_max_rss_kib()}",
            )
            reconstructed = _reconstruct_mutex_primals(primals, pairs, relaxed_indices, tol)
            verified = _verify_relaxed_mutex_pairs(
                handle, reconstructed, pairs, relaxed_indices, row_bounds, tol=tol
            )
            is_pure_lp = not has_non_mutex_int

            if not verified and is_pure_lp:
                refine_budget = remaining_solve_budget(
                    deadline, min_guard=min_guard, io_margin=io_margin
                )
                if refine_budget is not None:
                    basis = handle.getBasis()
                    has_basis = bool(getattr(basis, "valid", False))
                    _check_highs_ok(handle.clearSolver(), "clearSolver(refine)")
                    if has_basis:
                        _check_highs_ok(handle.setBasis(basis), "setBasis(refine)")
                        _set_highs_option(handle, "presolve", "off")
                    _set_highs_option(handle, "solver", "simplex")
                    try:
                        _set_highs_time_limit(handle, refine_budget)
                        if handle.run() == highspy.HighsStatus.kError:
                            raise RuntimeError("HiGHS Simplex 精修执行错误")
                        model_status = handle.getModelStatus()
                        feasible, objective, best_bound, gap, primals = _extract_solution_data(
                            handle, model_status
                        )
                    finally:
                        _set_highs_option(handle, "solver", "choose")
                        if has_basis:
                            _set_highs_option(handle, "presolve", "choose")
                    last_status = model_status
                    if feasible:
                        conflicting = [
                            idx
                            for idx in relaxed_indices
                            if float(primals[pairs[idx][1]]) > tol
                            and float(primals[pairs[idx][2]]) > tol
                        ]
                        conflicts = len(conflicting)
                        if conflicts == 0:
                            reconstructed = _reconstruct_mutex_primals(
                                primals, pairs, relaxed_indices, tol
                            )
                            verified = _verify_relaxed_mutex_pairs(
                                handle,
                                reconstructed,
                                pairs,
                                relaxed_indices,
                                row_bounds,
                                tol=tol,
                            )

            if conflicts == 0 and verified:
                assert objective is not None
                state.record(
                    objective_value=objective,
                    primals=reconstructed,
                    model_status=model_status,
                    best_bound=best_bound,
                    relative_gap=gap,
                    solve_domain="valid_relaxation",
                    original_model_verified=True,
                    sol_path=sol_path,
                )
                _log_stage(
                    "acceleration",
                    "applied",
                    status=(
                        f"requested={acceleration_mode},applied=on_demand_mutex,"
                        f"pairs={total_pairs},rounds={round_idx + 1},restored={restored_count}"
                    ),
                )
                return last_status

            if out_domain is not None:
                out_domain.append("original")
            return _run_original_fallback(
                handle,
                sol_path,
                deadline,
                acceleration_mode,
                pairs,
                relaxed_indices,
                row_bounds,
                state,
                round_count=round_idx + 1,
                min_guard=min_guard,
                io_margin=io_margin,
                reason="verification_failed",
                explicit_threads=explicit_threads,
                incumbent_primals=best_incumbent_primals,
                write_terminal_on_empty=write_terminal_on_empty,
            )

        # Family-wise restoration decision:
        # If one family exceeds 50% conflict rate (with >=100 pairs), promote ONLY that
        # family rather than globally restoring unrelated zero-conflict families.
        fam_conf: dict[int, list[int]] = {}
        for idx in conflicting:
            fam_conf.setdefault(fam_of[idx], []).append(idx)

        to_restore_set: set[int] = set(conflicting)
        for f, f_indices in fam_conf.items():
            f_total = fam_totals[f]
            if f_total >= 100 and (fam_restored[f] + len(f_indices)) * 2 > f_total:
                for idx in relaxed_indices:
                    if fam_of[idx] == f:
                        to_restore_set.add(idx)

        to_restore = sorted(to_restore_set)
        all_would_be_restored = (
            total_pairs >= 100 and (restored_count + len(to_restore)) >= total_pairs
        )
        single_family_bailout = (
            num_families <= 1
            and total_pairs >= 100
            and (restored_count + conflicts) * 2 > total_pairs
        )
        bailout = (
            (round_idx + 1 >= max_rounds)
            or (round_idx >= 2 and prev_conflicts is not None and conflicts >= prev_conflicts)
            or all_would_be_restored
            or single_family_bailout
            or (remaining_solve_budget(deadline, min_guard=min_guard, io_margin=io_margin) is None)
        )

        # Before entering MIP B&B (either next round or fallback), try one fast LP polish
        # projected from the LP relaxation so a verified incumbent is persisted & warm-started.
        if is_pure_lp_round and best_incumbent_primals is None:
            polish_avail = remaining_solve_budget(deadline, min_guard=min_guard, io_margin=io_margin)
            if polish_avail is not None and polish_avail > 1.0:
                polish_active = list(range(total_pairs)) if bailout else sorted(
                    set(range(total_pairs)) - (set(relaxed_indices) - to_restore_set)
                )
                polish_relaxed = [] if bailout else [
                    idx for idx in relaxed_indices if idx not in to_restore_set
                ]
                _restore_mutex_pairs_in_place(handle, pairs, to_restore, row_bounds)
                if bailout:
                    rem = [idx for idx in relaxed_indices if idx not in to_restore_set]
                    _restore_mutex_pairs_in_place(handle, pairs, rem, row_bounds)
                polish_res = _run_lp_polish_incumbent(
                    handle,
                    num_col=num_col,
                    primals=primals,
                    pairs=pairs,
                    active_pair_indices=polish_active,
                    relaxed_indices=polish_relaxed,
                    non_mutex_int_cols=non_mutex_int_cols,
                    non_mutex_bounds=non_mutex_bounds or {},
                    row_bounds=row_bounds,
                    budget=min(polish_avail * 0.25, 120.0),
                    tol=tol,
                )
                if polish_res is not None:
                    p_obj, p_primals = polish_res
                    best_incumbent_primals = p_primals
                    p_gap = None
                    if root_dual_bound is not None:
                        if state.sense == "minimize":
                            p_gap = max(0.0, p_obj - root_dual_bound) / max(1.0, abs(p_obj))
                        else:
                            p_gap = max(0.0, root_dual_bound - p_obj) / max(1.0, abs(p_obj))
                    state.record(
                        objective_value=p_obj,
                        primals=p_primals,
                        model_status=highspy.HighsModelStatus.kTimeLimit,
                        best_bound=root_dual_bound,
                        relative_gap=p_gap,
                        solve_domain="valid_relaxation" if root_dual_bound is not None else "restricted",
                        original_model_verified=True,
                        sol_path=sol_path,
                    )
                if bailout:
                    # Pairs were already restored above for polish; pass empty relaxed_indices.
                    _log_stage(
                        "mutex_round",
                        "end",
                        elapsed_seconds=round_elapsed,
                        status=(
                            f"round={round_idx},conflicts={conflicts},"
                            f"added={len(relaxed_indices)},rss_kib={_max_rss_kib()}"
                        ),
                    )
                    if out_domain is not None:
                        out_domain.append("original")
                    return _run_original_fallback(
                        handle,
                        sol_path,
                        deadline,
                        acceleration_mode,
                        pairs,
                        [],
                        row_bounds,
                        state,
                        round_count=round_idx + 1,
                        min_guard=min_guard,
                        io_margin=io_margin,
                        explicit_threads=explicit_threads,
                        incumbent_primals=best_incumbent_primals,
                        write_terminal_on_empty=write_terminal_on_empty,
                    )
                # Not bailing out: to_restore already restored; update bookkeeping & continue.
                for idx in to_restore:
                    fam_restored[fam_of[idx]] += 1
                relaxed_indices = [idx for idx in relaxed_indices if idx not in to_restore_set]
                restored_count += len(to_restore)
                prev_conflicts = conflicts
                _log_stage(
                    "mutex_round",
                    "end",
                    elapsed_seconds=round_elapsed,
                    status=(
                        f"round={round_idx},conflicts={conflicts},"
                        f"added={len(to_restore)},rss_kib={_max_rss_kib()}"
                    ),
                )
                continue

        if bailout:
            _log_stage(
                "mutex_round",
                "end",
                elapsed_seconds=round_elapsed,
                status=(
                    f"round={round_idx},conflicts={conflicts},"
                    f"added={len(relaxed_indices)},rss_kib={_max_rss_kib()}"
                ),
            )
            if out_domain is not None:
                out_domain.append("original")
            return _run_original_fallback(
                handle,
                sol_path,
                deadline,
                acceleration_mode,
                pairs,
                relaxed_indices,
                row_bounds,
                state,
                round_count=round_idx + 1,
                min_guard=min_guard,
                io_margin=io_margin,
                explicit_threads=explicit_threads,
                incumbent_primals=best_incumbent_primals,
                write_terminal_on_empty=write_terminal_on_empty,
            )

        _restore_mutex_pairs_in_place(handle, pairs, to_restore, row_bounds)
        for idx in to_restore:
            fam_restored[fam_of[idx]] += 1
        relaxed_indices = [idx for idx in relaxed_indices if idx not in to_restore_set]
        restored_count += len(to_restore)
        prev_conflicts = conflicts
        _log_stage(
            "mutex_round",
            "end",
            elapsed_seconds=round_elapsed,
            status=(
                f"round={round_idx},conflicts={conflicts},"
                f"added={len(to_restore)},rss_kib={_max_rss_kib()}"
            ),
        )

    if write_terminal_on_empty and not state.written and sol_path is not None:
        _write_solution_v1(
            sol_path,
            model_status=last_status,
            feasible=False,
            objective=None,
            best_bound=None,
            relative_gap=None,
            primals=(),
            solve_domain="valid_relaxation",
            original_model_verified=True,
            model_num_columns=state.model_num_columns,
        )
    return last_status


def _fetch_col_bounds(handle, cols: Sequence[int]) -> dict[int, tuple[float, float]]:
    if not cols:
        return {}
    sorted_cols = sorted(set(cols))
    bounds: dict[int, tuple[float, float]] = {}
    for start in range(0, len(sorted_cols), _HIGHS_QUERY_CHUNK):
        chunk = sorted_cols[start : start + _HIGHS_QUERY_CHUNK]
        st, _n, _cost, lo, hi, _nnz = handle.getCols(len(chunk), chunk)
        _check_highs_ok(st, "getCols(bounds)")
        for i, col in enumerate(chunk):
            bounds[col] = (float(lo[i]), float(hi[i]))
    return bounds


def _seed_zero_columns(plan):
    """Try an idle largest family; this is only a checked primal heuristic.

    Fixing both complementary flows can expose otherwise long chains of
    zero equalities to presolve. Family size comes from matrix metadata,
    without interpreting devices, names, units, or engineering semantics.
    """
    if not plan.pair_families:
        return plan.global_continuous_cols
    family = Counter(plan.pair_families).most_common(1)[0][0]
    return sorted(set(plan.global_continuous_cols) | {
        col for pair, current in zip(plan.pairs, plan.pair_families, strict=True)
        if current == family for col in pair[1:3]
    })


def _run_structured_milp(
    handle,
    sol_path: str,
    deadline: float,
    acceleration_mode: str,
    plan: _AccelerationPlan,
    row_bounds: Mapping[int, tuple[float, float]],
    state: _SolveState,
    *,
    min_guard: float,
    io_margin: float,
    max_rounds: int,
    explicit_threads: int | None,
):
    """Unified structured MILP pipeline: Universal Root IPM -> Strategic Branching / LP Polishing -> Lazy Complementarity."""
    import highspy

    num_col = int(handle.getNumCol())
    pairs = plan.pairs
    strategic_cols = plan.strategic_int_cols
    step_cols = plan.step_int_cols
    all_non_mutex_ints = sorted(set(strategic_cols) | set(step_cols))

    seed = None
    seed_budget = remaining_solve_budget(deadline, min_guard=min_guard, io_margin=io_margin)
    if (sol_path is not None and num_col >= _LARGE_MIP_SINGLE_THREAD_COLS
            and len(pairs) >= 100_000 and plan.has_explicit_int_metadata
            and seed_budget is not None):
        seed = _run_lp_polish_incumbent(
            handle, num_col=num_col, primals=None, pairs=pairs,
            active_pair_indices=range(len(pairs)), relaxed_indices=(),
            non_mutex_int_cols=all_non_mutex_ints,
            non_mutex_bounds=_fetch_col_bounds(handle, all_non_mutex_ints),
            row_bounds=row_bounds, budget=min(120.0, seed_budget * 0.5),
            tol=_MUTEX_CONFLICT_TOLERANCE,
            zero_cols=_seed_zero_columns(plan),
        )
        if seed is not None:
            seed_obj, seed_primals = seed
            state.record(objective_value=seed_obj, primals=seed_primals,
                         model_status=highspy.HighsModelStatus.kTimeLimit,
                         solve_domain="restricted", original_model_verified=True,
                         sol_path=sol_path)

    if not all_non_mutex_ints:
        return _run_on_demand_mutex_recovery(
            handle,
            sol_path,
            deadline,
            acceleration_mode,
            pairs,
            row_bounds,
            state,
            min_guard=min_guard,
            io_margin=io_margin,
            max_rounds=max_rounds,
            pair_families=plan.pair_families,
            family_names=plan.family_names,
            has_non_mutex_int=(False if plan.has_explicit_int_metadata else None),
            explicit_threads=explicit_threads,
            initial_incumbent=seed[1] if seed is not None else None,
        )

    non_mutex_bounds = _fetch_col_bounds(handle, all_non_mutex_ints)
    can_enum_strategic = (
        len(step_cols) == 0
        and 1 <= len(strategic_cols) <= _MAX_STRATEGIC_ENUM_BINARIES
        and all(
            non_mutex_bounds[c][0] == 0.0 and non_mutex_bounds[c][1] == 1.0
            for c in strategic_cols
        )
    )

    # Stage 2: Universal Root LP Relaxation (relax ALL complementarity pairs AND all non-mutex ints).
    _relax_mutex_pairs_in_place(handle, pairs, row_bounds)
    n_int = len(all_non_mutex_ints)
    _check_highs_ok(
        handle.changeColsIntegrality(n_int, all_non_mutex_ints, [highspy.HighsVarType.kContinuous] * n_int),
        "changeColsIntegrality(root_relax)",
    )

    root_budget = remaining_solve_budget(deadline, min_guard=min_guard, io_margin=io_margin)
    if root_budget is None:
        _check_highs_ok(
            handle.changeColsIntegrality(n_int, all_non_mutex_ints, [highspy.HighsVarType.kInteger] * n_int),
            "changeColsIntegrality(root_restore)",
        )
        _restore_mutex_pairs_in_place(handle, pairs, list(range(len(pairs))), row_bounds)
        if not state.written:
            _write_solution_v1(
                sol_path,
                model_status=highspy.HighsModelStatus.kTimeLimit,
                feasible=False,
                objective=None,
                best_bound=None,
                relative_gap=None,
                primals=(),
                solve_domain="valid_relaxation",
                original_model_verified=True,
                model_num_columns=state.model_num_columns,
            )
        return highspy.HighsModelStatus.kTimeLimit

    use_ipm = num_col >= _IPM_LP_MIN_COLS
    _set_highs_time_limit(handle, root_budget, cumulative=True)
    root_started = time.monotonic()
    root_method = "simplex"
    if use_ipm:
        root_method = _set_root_lp_solver(handle, num_col)
    try:
        if handle.run() == highspy.HighsStatus.kError:
            raise RuntimeError("HiGHS 根节点 LP 松弛求解错误")
        root_elapsed = time.monotonic() - root_started
        root_status = handle.getModelStatus()
        root_feasible, root_obj, _rb, _rg, root_primals = _extract_solution_data(handle, root_status)
    finally:
        if use_ipm:
            _set_highs_option(handle, "solver", "choose")

    _log_stage(
        f"root_{root_method}",
        "end",
        elapsed_seconds=root_elapsed,
        status=(
            f"model_status={root_status},feasible={root_feasible},"
            f"obj={root_obj if root_obj is not None else 'none'},"
            f"strategic={len(strategic_cols)},step={len(step_cols)},"
            f"pairs={len(pairs)},rss_kib={_max_rss_kib()}"
        ),
    )

    if root_status == highspy.HighsModelStatus.kInfeasible:
        _check_highs_ok(
            handle.changeColsIntegrality(n_int, all_non_mutex_ints, [highspy.HighsVarType.kInteger] * n_int),
            "changeColsIntegrality(root_restore)",
        )
        _write_solution(
            handle,
            root_status,
            sol_path,
            solve_domain="valid_relaxation",
            original_model_verified=True,
            model_num_columns=state.model_num_columns,
        )
        return root_status

    root_dual_bound: float | None = (
        float(root_obj)
        if (root_status == highspy.HighsModelStatus.kOptimal and root_feasible and root_obj is not None)
        else None
    )

    # NOTE: Never round a near-integer root LP solution without fixing all integer columns
    # and solving the full fixed LP on `handle` (rounding even 5e-7 can violate large-M rows
    # and invalidate the unrounded LP objective). Case B checks every fixed branch via a full
    # LP solve; Case C checks via `_run_lp_polish_incumbent` below.

    # Case B: Exact low-dimensional strategic binary enumeration (<= 4 binaries, 0 step ints).
    if can_enum_strategic:
        root_vals = (
            [float(root_primals[c]) for c in strategic_cols]
            if (root_feasible and len(root_primals) == num_col)
            else [0.5] * len(strategic_cols)
        )
        combos = sorted(
            itertools.product((0.0, 1.0), repeat=len(strategic_cols)),
            key=lambda combo: sum(abs(combo[i] - root_vals[i]) for i in range(len(strategic_cols))),
        )
        best_branch_obj: float | None = None
        best_branch_primals: array | None = None
        branch_dual_bounds: list[float] = []
        all_proven = True
        fathomed_globally = False
        proven_unbounded = False
        terminal_non_opt_status = None
        k_strat = len(strategic_cols)
        strat_list = list(strategic_cols)

        try:
            for branch_idx, combo in enumerate(combos):
                branch_budget = remaining_solve_budget(deadline, min_guard=min_guard, io_margin=io_margin)
                if branch_budget is None:
                    all_proven = False
                    terminal_non_opt_status = highspy.HighsModelStatus.kTimeLimit
                    break
                _check_highs_ok(handle.clearSolver(), "clearSolver(branch)")
                vals = list(combo)
                _check_highs_ok(
                    handle.changeColsBounds(k_strat, strat_list, vals, vals),
                    "changeColsBounds(branch_fix)",
                )
                branch_state = _SolveState(
                    sense=state.sense,
                    sol_path=None,
                    model_num_columns=state.model_num_columns,
                )
                branch_primals_holder: list[array] = []
                branch_bound_holder: list[float | None] = [None]
                branch_domain: list[str] = []
                branch_pruned_bound: list[float] = []
                orig_record = branch_state.record

                def _capture_record(*args, _orig=orig_record, _ph=branch_primals_holder, _bh=branch_bound_holder, **kwargs):
                    ok = _orig(*args, **kwargs)
                    if ok:
                        _ph.clear()
                        _ph.append(array("d", kwargs["primals"]))
                        _bh[0] = kwargs.get("best_bound")
                    return ok

                branch_state.record = _capture_record  # type: ignore[method-assign]
                branch_started = time.monotonic()
                if pairs:
                    b_status = _run_on_demand_mutex_recovery(
                        handle,
                        None,
                        deadline,
                        acceleration_mode,
                        pairs,
                        row_bounds,
                        branch_state,
                        min_guard=min_guard,
                        io_margin=io_margin,
                        max_rounds=max_rounds,
                        pair_families=plan.pair_families,
                        family_names=plan.family_names,
                        has_non_mutex_int=False,
                        explicit_threads=explicit_threads,
                        write_terminal_on_empty=False,
                        cutoff_bound=best_branch_obj,
                        out_domain=branch_domain,
                        out_pruned_bound=branch_pruned_bound,
                    )
                else:
                    branch_domain.append("original")
                    use_branch_ipm = num_col >= _IPM_LP_MIN_COLS
                    _set_highs_time_limit(handle, branch_budget, cumulative=True)
                    if use_branch_ipm:
                        _set_root_lp_solver(handle, num_col)
                    try:
                        if handle.run() == highspy.HighsStatus.kError:
                            raise RuntimeError("HiGHS 战略分支 LP 求解错误")
                        b_status = handle.getModelStatus()
                        b_feas, b_obj, b_bb, b_gap, b_primals = _extract_solution_data(handle, b_status)
                    finally:
                        if use_branch_ipm:
                            _set_highs_option(handle, "solver", "choose")
                    if b_feas and b_obj is not None:
                        branch_state.record(
                            objective_value=b_obj,
                            primals=b_primals,
                            model_status=b_status,
                            best_bound=b_bb,
                            relative_gap=b_gap,
                            solve_domain="original",
                            original_model_verified=True,
                        )
                branch_elapsed = time.monotonic() - branch_started
                _log_stage(
                    "strategic_branch",
                    "end",
                    elapsed_seconds=branch_elapsed,
                    status=(
                        f"branch={branch_idx}/{len(combos)},combo={combo},"
                        f"model_status={b_status},obj={branch_state.best_obj},"
                        f"pruned={bool(branch_pruned_bound)},rss_kib={_max_rss_kib()}"
                    ),
                )
                if b_status == highspy.HighsModelStatus.kInfeasible:
                    continue
                if b_status == highspy.HighsModelStatus.kUnbounded and "original" in branch_domain:
                    # A proven unbounded ray on an original-domain fixed-integer branch
                    # proves the original MILP itself is unbounded.
                    proven_unbounded = True
                    all_proven = False
                    break
                if branch_pruned_bound:
                    branch_dual_bounds.append(branch_pruned_bound[0])
                    continue
                if branch_state.best_obj is not None and branch_primals_holder:
                    cand_obj = branch_state.best_obj
                    is_better = (
                        best_branch_obj is None
                        or (state.sense == "minimize" and cand_obj < best_branch_obj)
                        or (state.sense == "maximize" and cand_obj > best_branch_obj)
                    )
                    if is_better:
                        best_branch_obj = cand_obj
                        best_branch_primals = branch_primals_holder[0]
                        cur_gap = None
                        if root_dual_bound is not None:
                            if state.sense == "minimize":
                                cur_gap = max(0.0, cand_obj - root_dual_bound) / max(1.0, abs(cand_obj))
                            else:
                                cur_gap = max(0.0, root_dual_bound - cand_obj) / max(1.0, abs(cand_obj))
                        state.record(
                            objective_value=cand_obj,
                            primals=best_branch_primals,
                            model_status=highspy.HighsModelStatus.kTimeLimit,
                            best_bound=root_dual_bound,
                            relative_gap=cur_gap,
                            solve_domain="valid_relaxation",
                            original_model_verified=True,
                            sol_path=sol_path,
                        )
                if b_status == highspy.HighsModelStatus.kOptimal and branch_state.best_obj is not None:
                    b_bound = branch_bound_holder[0] if branch_bound_holder[0] is not None else branch_state.best_obj
                    branch_dual_bounds.append(float(b_bound))
                    # Global fathoming: if a verified original-model integer solution closes
                    # against the certified global root bound along the original objective
                    # direction within optimality tolerance, all remaining combinations are fathomed.
                    if root_dual_bound is not None and best_branch_obj is not None and branch_idx + 1 < len(combos):
                        opt_tol = max(_FATHOM_ABS_TOL, _FATHOM_REL_TOL * abs(root_dual_bound))
                        if state.sense == "minimize":
                            closed = best_branch_obj <= root_dual_bound + opt_tol
                            signed_gap = (best_branch_obj - root_dual_bound) / max(1.0, abs(best_branch_obj))
                        else:
                            closed = best_branch_obj >= root_dual_bound - opt_tol
                            signed_gap = (root_dual_bound - best_branch_obj) / max(1.0, abs(best_branch_obj))
                        if closed:
                            fathomed_globally = True
                            _log_stage(
                                "strategic_branch",
                                "fathomed",
                                status=(
                                    f"branch={branch_idx}/{len(combos)},obj={best_branch_obj},"
                                    f"root_bound={root_dual_bound},signed_rel_gap={signed_gap:.3e}"
                                ),
                            )
                            break
                else:
                    all_proven = False
                    terminal_non_opt_status = b_status
        finally:
            _check_highs_ok(
                handle.changeColsBounds(k_strat, strat_list, [0.0] * k_strat, [1.0] * k_strat),
                "changeColsBounds(branch_restore)",
            )
            _check_highs_ok(
                handle.changeColsIntegrality(
                    k_strat, strat_list, [highspy.HighsVarType.kInteger] * k_strat
                ),
                "changeColsIntegrality(branch_restore)",
            )

        if proven_unbounded:
            _write_solution_v1(
                sol_path,
                model_status=highspy.HighsModelStatus.kUnbounded,
                feasible=False,
                objective=None,
                best_bound=None,
                relative_gap=None,
                primals=(),
                solve_domain="original",
                original_model_verified=True,
                model_num_columns=state.model_num_columns,
            )
            state.written = True
            return highspy.HighsModelStatus.kUnbounded

        if all_proven:
            if best_branch_obj is None or best_branch_primals is None:
                _write_solution_v1(
                    sol_path,
                    model_status=highspy.HighsModelStatus.kInfeasible,
                    feasible=False,
                    objective=None,
                    best_bound=None,
                    relative_gap=None,
                    primals=(),
                    solve_domain="valid_relaxation",
                    original_model_verified=True,
                    model_num_columns=state.model_num_columns,
                )
                return highspy.HighsModelStatus.kInfeasible
            if fathomed_globally:
                assert root_dual_bound is not None
                # When stopped early before enumerating all combinations, ONLY the certified
                # global root relaxation bound is a valid global dual bound.
                global_bound = root_dual_bound
            elif state.sense == "minimize":
                global_bound = min(min(branch_dual_bounds), best_branch_obj)
                if root_dual_bound is not None:
                    global_bound = max(global_bound, min(root_dual_bound, best_branch_obj))
            else:
                global_bound = max(max(branch_dual_bounds), best_branch_obj)
                if root_dual_bound is not None:
                    global_bound = min(global_bound, max(root_dual_bound, best_branch_obj))
            if state.sense == "minimize":
                rel_gap = max(0.0, best_branch_obj - global_bound) / max(1.0, abs(best_branch_obj))
            else:
                rel_gap = max(0.0, global_bound - best_branch_obj) / max(1.0, abs(best_branch_obj))
            state.record(
                sol_path=sol_path,
                model_status=highspy.HighsModelStatus.kOptimal,
                objective_value=best_branch_obj,
                best_bound=global_bound,
                relative_gap=rel_gap,
                primals=best_branch_primals,
                solve_domain="valid_relaxation",
                original_model_verified=True,
            )
            return highspy.HighsModelStatus.kOptimal

        final_status = (
            terminal_non_opt_status
            if terminal_non_opt_status is not None
            else highspy.HighsModelStatus.kTimeLimit
        )
        if not state.written:
            _write_solution_v1(
                sol_path,
                model_status=final_status,
                feasible=False,
                objective=None,
                best_bound=root_dual_bound,
                relative_gap=None,
                primals=(),
                solve_domain="valid_relaxation",
                original_model_verified=True,
                model_num_columns=state.model_num_columns,
            )
        return final_status

    # Case C: General MILP (>4 strategic ints or step ints) ->
    # Stage 3 LP Polishing warm start (fixes all non-mutex ints and solves full LP to verify
    # every original row/bound and recompute exact objective).
    incumbent_primals: array | None = None
    if root_feasible and len(root_primals) == num_col:
        polish_avail = remaining_solve_budget(deadline, min_guard=min_guard, io_margin=io_margin)
        if polish_avail is not None and polish_avail > 1.0:
            polish_res = _run_lp_polish_incumbent(
                handle,
                num_col=num_col,
                primals=root_primals,
                pairs=pairs,
                active_pair_indices=(),
                relaxed_indices=list(range(len(pairs))),
                non_mutex_int_cols=all_non_mutex_ints,
                non_mutex_bounds=non_mutex_bounds,
                row_bounds=row_bounds,
                budget=min(polish_avail * 0.2, 60.0),
                tol=_MUTEX_CONFLICT_TOLERANCE,
            )
            if polish_res is not None:
                p_obj, p_primals = polish_res
                incumbent_primals = p_primals
                p_gap = None
                if root_dual_bound is not None:
                    if state.sense == "minimize":
                        p_gap = max(0.0, p_obj - root_dual_bound) / max(1.0, abs(p_obj))
                    else:
                        p_gap = max(0.0, root_dual_bound - p_obj) / max(1.0, abs(p_obj))
                # Only conclude kOptimal when the FULL fixed-integer LP solved to optimal,
                # all relaxed pairs verified, AND recomputed p_obj matches root_dual_bound.
                if root_dual_bound is not None and p_gap is not None and p_gap <= _FATHOM_REL_TOL:
                    _check_highs_ok(
                        handle.changeColsIntegrality(
                            n_int, all_non_mutex_ints, [highspy.HighsVarType.kInteger] * n_int
                        ),
                        "changeColsIntegrality(general_restore)",
                    )
                    certified_bound = (
                        min(root_dual_bound, p_obj) if state.sense == "minimize" else max(root_dual_bound, p_obj)
                    )
                    state.record(
                        objective_value=p_obj,
                        primals=p_primals,
                        model_status=highspy.HighsModelStatus.kOptimal,
                        best_bound=certified_bound,
                        relative_gap=p_gap,
                        solve_domain="valid_relaxation",
                        original_model_verified=True,
                        sol_path=sol_path,
                    )
                    return highspy.HighsModelStatus.kOptimal
                state.record(
                    objective_value=p_obj,
                    primals=p_primals,
                    model_status=highspy.HighsModelStatus.kTimeLimit,
                    best_bound=root_dual_bound,
                    relative_gap=p_gap,
                    solve_domain="valid_relaxation" if root_dual_bound is not None else "restricted",
                    original_model_verified=True,
                    sol_path=sol_path,
                )

    _check_highs_ok(
        handle.changeColsIntegrality(n_int, all_non_mutex_ints, [highspy.HighsVarType.kInteger] * n_int),
        "changeColsIntegrality(general_restore)",
    )
    if pairs:
        return _run_on_demand_mutex_recovery(
            handle,
            sol_path,
            deadline,
            acceleration_mode,
            pairs,
            row_bounds,
            state,
            min_guard=min_guard,
            io_margin=io_margin,
            max_rounds=max_rounds,
            pair_families=plan.pair_families,
            family_names=plan.family_names,
            has_non_mutex_int=True,
            non_mutex_int_cols=all_non_mutex_ints,
            non_mutex_bounds=non_mutex_bounds,
            explicit_threads=explicit_threads,
            initial_incumbent=incumbent_primals,
        )

    solve_budget = remaining_solve_budget(deadline, min_guard=min_guard, io_margin=io_margin)
    if solve_budget is None:
        if not state.written:
            _write_solution_v1(
                sol_path,
                model_status=highspy.HighsModelStatus.kTimeLimit,
                feasible=False,
                objective=None,
                best_bound=root_dual_bound,
                relative_gap=None,
                primals=(),
                solve_domain="valid_relaxation",
                original_model_verified=True,
                model_num_columns=state.model_num_columns,
            )
        return highspy.HighsModelStatus.kTimeLimit
    _prepare_mip_run(
        handle,
        num_col=num_col,
        explicit_threads=explicit_threads,
        incumbent_primals=incumbent_primals,
    )
    _set_highs_time_limit(handle, solve_budget, cumulative=False)
    with _timed_stage("run"):
        if handle.run() == highspy.HighsStatus.kError:
            raise RuntimeError("HiGHS MIP 求解执行错误")
    mip_status = handle.getModelStatus()
    state.record_from_handle(
        handle,
        mip_status,
        solve_domain="original",
        original_model_verified=True,
        sol_path=sol_path,
    )
    if not state.written:
        _write_unrecorded_terminal_solution(
            handle,
            mip_status,
            sol_path,
            solve_domain="original",
            model_num_columns=state.model_num_columns,
        )
    return mip_status


def _run_sos1_solve(handle, sol_path, deadline, sos1, plan, state, *,
                    acceleration_mode, min_guard, io_margin, max_rounds, threads):
    """Exact SOS1 branch-and-bound on zero bounds, with one shared deadline.

    Every node relaxes only the unresolved SOS1 sets. The children x=0 and
    y=0 cover that set exactly, even when either variable is unbounded.
    A node's certified relaxation bound can prune it; only primals satisfying
    every original SOS1 set may become an incumbent.
    """
    import highspy

    members = sorted({col for pair in sos1 for col in pair})
    bounds = _fetch_col_bounds(handle, members)
    row_bounds = _snapshot_mutex_row_bounds(handle, plan.pairs) if plan is not None else {}
    pending = [(frozenset(), None)]
    closed_bounds = []
    unresolved_bounds = []
    best_primals = None
    best_obj = None
    root_bound = None
    node_count = 0
    previous_cuts = frozenset()
    minimizing = state.sense == "minimize"
    final_status = highspy.HighsModelStatus.kTimeLimit
    native_mip = False

    def prunable(bound):
        if bound is None or best_obj is None:
            return False
        tol = max(_FATHOM_ABS_TOL, _FATHOM_REL_TOL * max(1.0, abs(best_obj)))
        return bound >= best_obj - tol if minimizing else bound <= best_obj + tol

    seed_budget = remaining_solve_budget(deadline, min_guard=min_guard, io_margin=io_margin)
    if (plan is not None and int(handle.getNumCol()) >= _LARGE_MIP_SINGLE_THREAD_COLS
            and len(plan.pairs) >= 100_000 and plan.has_explicit_int_metadata
            and seed_budget is not None):
        zero_sos = sorted({x for x, _ in sos1})
        if all(bounds[col][0] <= 0.0 <= bounds[col][1] for col in zero_sos):
            try:
                for col in zero_sos:
                    _check_highs_ok(handle.changeColBounds(col, 0.0, 0.0), "seed SOS1 zero part")
                ints = sorted(set(plan.strategic_int_cols) | set(plan.step_int_cols))
                seed = _run_lp_polish_incumbent(
                    handle, num_col=int(handle.getNumCol()), primals=None, pairs=plan.pairs,
                    active_pair_indices=range(len(plan.pairs)), relaxed_indices=(),
                    non_mutex_int_cols=ints, non_mutex_bounds=_fetch_col_bounds(handle, ints),
                    row_bounds=row_bounds, budget=min(120.0, seed_budget * 0.5),
                    tol=_MUTEX_CONFLICT_TOLERANCE, zero_cols=_seed_zero_columns(plan),
                )
            finally:
                for col in zero_sos:
                    _check_highs_ok(handle.changeColBounds(col, *bounds[col]), "restore SOS1 seed")
            if seed is not None:
                best_obj, best_primals = seed
                state.record(objective_value=best_obj, primals=best_primals,
                             model_status=highspy.HighsModelStatus.kTimeLimit,
                             solve_domain="restricted", original_model_verified=True,
                             sol_path=sol_path)

    while pending and remaining_solve_budget(deadline, min_guard=min_guard, io_margin=io_margin):
        cuts, inherited_bound = pending.pop()
        if prunable(inherited_bound):
            closed_bounds.append(inherited_bound)
            continue
        if any(not (bounds[col][0] <= 0.0 <= bounds[col][1]) for col in cuts):
            continue
        for col in previous_cuts - cuts:
            _check_highs_ok(handle.changeColBounds(col, *bounds[col]), "restore SOS1 branch")
        for col in cuts - previous_cuts:
            _check_highs_ok(handle.changeColBounds(col, 0.0, 0.0), "fix SOS1 branch")
        previous_cuts = cuts
        child = _SolveState(sense=state.sense, retain_primals=True)
        node_started = time.monotonic()
        if plan is not None and (plan.pairs or plan.strategic_int_cols or plan.step_int_cols):
            status = _run_structured_milp(
                handle, None, deadline, acceleration_mode, plan, row_bounds, child,
                min_guard=min_guard, io_margin=io_margin, max_rounds=max_rounds,
                explicit_threads=threads,
            )
        else:
            budget = remaining_solve_budget(deadline, min_guard=min_guard, io_margin=io_margin)
            if budget is None:
                pending.append((cuts, inherited_bound))
                break
            # The first native node has runtime zero. Thereafter retain its
            # LP/MIP clock type before bound changes invalidate HiGHS info.
            _set_highs_time_limit(handle, budget, cumulative=not native_mip)
            if handle.run() == highspy.HighsStatus.kError:
                raise RuntimeError("SOS1 节点求解失败")
            status = handle.getModelStatus()
            native_mip = native_mip or handle.getInfo().mip_node_count >= 0
            child.record_from_handle(handle, status, solve_domain="valid_relaxation")
        node_count += 1
        bound = child.best_bound if child.best_bound is not None else inherited_bound
        if node_count == 1:
            root_bound = bound
            if prunable(root_bound):
                closed_bounds = [root_bound]
                pending.clear()
                unresolved_bounds.clear()
                final_status = highspy.HighsModelStatus.kOptimal
                break
        if status == highspy.HighsModelStatus.kInfeasible:
            continue
        unbounded = status in (highspy.HighsModelStatus.kUnbounded,
                               highspy.HighsModelStatus.kUnboundedOrInfeasible)
        free_pair = (next(((x, y) for x, y in sos1 if x not in cuts and y not in cuts), None)
                     if unbounded else None)
        if status == highspy.HighsModelStatus.kUnboundedOrInfeasible and free_pair is None:
            # Presolve can leave an integer-infeasible leaf ambiguous when its
            # LP relaxation is unbounded. Resolve that leaf without presolve;
            # an ambiguous leaf cannot terminate the rest of the SOS1 tree.
            budget = remaining_solve_budget(deadline, min_guard=min_guard, io_margin=io_margin)
            if budget is not None:
                option_status, presolve = handle.getOptionValue("presolve")
                _check_highs_ok(option_status, "read SOS1 presolve option")
                _set_highs_option(handle, "presolve", "off")
                try:
                    is_mip = native_mip or (plan is not None and bool(
                        plan.pairs or plan.strategic_int_cols or plan.step_int_cols))
                    _set_highs_time_limit(handle, budget, cumulative=not is_mip)
                    if handle.run() == highspy.HighsStatus.kError:
                        raise RuntimeError("SOS1 歧义节点判别失败")
                    status = handle.getModelStatus()
                    native_mip = native_mip or handle.getInfo().mip_node_count >= 0
                    child = _SolveState(sense=state.sense, retain_primals=True)
                    child.record_from_handle(handle, status, solve_domain="valid_relaxation")
                    bound = child.best_bound if child.best_bound is not None else inherited_bound
                finally:
                    _set_highs_option(handle, "presolve", presolve)
            if status == highspy.HighsModelStatus.kInfeasible:
                continue
            if status == highspy.HighsModelStatus.kUnboundedOrInfeasible:
                unresolved_bounds.append(bound)
                continue
        if status == highspy.HighsModelStatus.kUnbounded and free_pair is None:
            final_status = status
            break
        primals = child.best_primals
        conflicts = ([(x, y) for x, y in sos1
                      if abs(primals[x]) > _MUTEX_CONFLICT_TOLERANCE
                      and abs(primals[y]) > _MUTEX_CONFLICT_TOLERANCE]
                     if primals is not None else [])
        _log_stage("sos1_node", "end", elapsed_seconds=time.monotonic() - node_started,
                   status=f"node={node_count},status={status},conflicts={len(conflicts)}")
        if primals is not None and not conflicts:
            obj = child.best_obj
            if best_obj is None or (obj < best_obj if minimizing else obj > best_obj):
                best_obj, best_primals = obj, primals
                gap = (abs(obj - root_bound) / max(1.0, abs(obj))
                       if root_bound is not None else None)
                state.record(objective_value=obj, primals=primals,
                             model_status=highspy.HighsModelStatus.kTimeLimit,
                             best_bound=root_bound, relative_gap=gap,
                             solve_domain="valid_relaxation", original_model_verified=True,
                             sol_path=sol_path)
            if prunable(root_bound):
                closed_bounds = [root_bound]
                pending.clear()
                unresolved_bounds.clear()
                final_status = highspy.HighsModelStatus.kOptimal
                break
            if free_pair is not None:
                pending.append((cuts | {free_pair[1]}, bound))
                pending.append((cuts | {free_pair[0]}, bound))
            elif child.best_is_optimal:
                closed_bounds.append(bound)
            else:
                unresolved_bounds.append(bound)
            continue
        if not conflicts:
            if free_pair is not None:
                conflicts = [free_pair]
            else:
                unresolved_bounds.append(bound)
                continue
        x, y = max(conflicts, key=lambda pair: min(abs(primals[pair[0]]), abs(primals[pair[1]]))) if primals is not None else conflicts[0]
        # Depth first: first zero the smaller part of the relaxation solution.
        first, second = ((x, y) if primals is None or abs(primals[x]) <= abs(primals[y]) else (y, x))
        pending.append((cuts | {second}, bound))
        pending.append((cuts | {first}, bound))
    else:
        if not pending and not unresolved_bounds:
            final_status = (highspy.HighsModelStatus.kOptimal if best_obj is not None
                            else highspy.HighsModelStatus.kInfeasible)

    for col in previous_cuts:
        _check_highs_ok(handle.changeColBounds(col, *bounds[col]), "restore SOS1 original bounds")
    all_bounds = closed_bounds + unresolved_bounds + [bound for _, bound in pending]
    global_bound = ((min(all_bounds) if minimizing else max(all_bounds))
                    if all_bounds and all(bound is not None for bound in all_bounds) else root_bound)
    original_unbounded = final_status == highspy.HighsModelStatus.kUnbounded
    if original_unbounded:
        global_bound = None
    if best_primals is not None and not original_unbounded:
        gap = (abs(best_obj - global_bound) / max(1.0, abs(best_obj))
               if global_bound is not None else None)
        state.record(objective_value=best_obj, primals=best_primals,
                     model_status=final_status, best_bound=global_bound, relative_gap=gap,
                     solve_domain="valid_relaxation", original_model_verified=True,
                     sol_path=sol_path)
    else:
        _write_solution_v1(sol_path, model_status=str(final_status), feasible=False,
                           objective=None, best_bound=global_bound, relative_gap=None,
                           primals=(), solve_domain="original" if original_unbounded else "valid_relaxation",
                           original_model_verified=(final_status != highspy.HighsModelStatus.kTimeLimit),
                           model_num_columns=state.model_num_columns)
    return final_status


def _run_accelerated_solve(
    mps_path: str,
    sol_path: str,
    time_limit: float,
    seed: int,
    *,
    acceleration_mode: str,
    acceleration_file: str | None = None,
    report_model_columns: bool = False,
    threads: int | None = None,
    min_guard: float = _DEFAULT_MIN_SOLVE_GUARD_SECONDS,
    io_margin: float = _DEFAULT_IO_MARGIN_SECONDS,
    max_rounds: int = _DEFAULT_MAX_MUTEX_ROUNDS,
    stages: Sequence[Callable] | None = None,
) -> tuple[object, object, _SolveState]:
    """正式加速求解路径：统一单调截止时钟 + 按需互斥恢复 + 被松弛互斥对轻量核查。"""
    import highspy

    if acceleration_mode not in _ACCELERATION_MODES:
        raise ValueError(f"非法加速模式: {acceleration_mode!r}")
    if max_rounds <= 0:
        raise ValueError(f"max_rounds 须为正整数: {max_rounds!r}")
    if acceleration_mode != "off" and stages is None and acceleration_file is None:
        raise ValueError("acceleration_mode=on_demand_mutex 需要 --acceleration_file")
    deadline = time.monotonic() + time_limit
    handle = highspy.Highs()
    with _timed_stage("read_model"):
        sos1 = _read_model(handle, mps_path)
    sense_status, obj_sense = handle.getObjectiveSense()
    if sense_status != highspy.HighsStatus.kOk:
        raise RuntimeError(f"HiGHS 无法读取目标方向 (status={sense_status})")
    num_col = int(handle.getNumCol())
    num_row = int(handle.getNumRow())
    model_num_columns = num_col if report_model_columns else None
    state = _SolveState(
        sense=obj_sense,
        sol_path=sol_path,
        model_num_columns=model_num_columns,
    )
    _set_highs_option(handle, "random_seed", seed)
    resolved_threads = _resolve_solver_threads(threads, num_col=num_col)
    if resolved_threads is not None:
        _set_highs_option(handle, "threads", resolved_threads)

    if sos1:
        plan = (_load_structured_acceleration(
            acceleration_file, expected_num_col=num_col, expected_num_row=num_row,
        ) if acceleration_mode != "off" and acceleration_file is not None else None)
    elif stages is None:
        assert acceleration_file is not None
        plan = _load_structured_acceleration(
            acceleration_file, expected_num_col=num_col, expected_num_row=num_row,
        )
    else:
        plan = None
    _write_initial_status(sol_path, num_col)

    if sos1:
        last_status = _run_sos1_solve(
            handle, sol_path, deadline, sos1, plan, state,
            acceleration_mode=acceleration_mode, min_guard=min_guard, io_margin=io_margin,
            max_rounds=max_rounds, threads=threads,
        )
        return handle, last_status, state

    if stages is None:
        assert plan is not None
        if plan.pairs or plan.strategic_int_cols or plan.step_int_cols:
            row_bounds = _snapshot_mutex_row_bounds(handle, plan.pairs)
            last_status = _run_structured_milp(
                handle,
                sol_path,
                deadline,
                acceleration_mode,
                plan,
                row_bounds,
                state,
                min_guard=min_guard,
                io_margin=io_margin,
                max_rounds=max_rounds,
                explicit_threads=threads,
            )
            return handle, last_status, state

        def _original_stage(cur_handle, _budget: float):
            with _timed_stage("run"):
                if cur_handle.run() == highspy.HighsStatus.kError:
                    raise RuntimeError("HiGHS 求解执行错误")
            return cur_handle.getModelStatus(), "original"

        stage_list: Sequence[Callable] = (_original_stage,)
    else:
        stage_list = stages

    last_status = highspy.HighsModelStatus.kTimeLimit
    last_domain = "original"
    for stage_fn in stage_list:
        solve_budget = remaining_solve_budget(deadline, min_guard=min_guard, io_margin=io_margin)
        if solve_budget is None:
            _log_stage("run", "skipped", status="budget_exhausted")
            break
        _set_highs_option(handle, "time_limit", solve_budget)
        stage_result = stage_fn(handle, solve_budget)
        if isinstance(stage_result, tuple):
            stage_status = stage_result[0]
            stage_domain = stage_result[1]
            subdomain_status = stage_result[2] if len(stage_result) > 2 else None
            subdomain_best_bound = stage_result[3] if len(stage_result) > 3 else None
            subdomain_relative_gap = stage_result[4] if len(stage_result) > 4 else None
        else:
            stage_status = stage_result
            stage_domain = "original"
            subdomain_status = None
            subdomain_best_bound = None
            subdomain_relative_gap = None
        last_status = stage_status
        last_domain = stage_domain
        state.record_from_handle(
            handle,
            stage_status,
            solve_domain=stage_domain,
            original_model_verified=True,
            subdomain_status=subdomain_status,
            subdomain_best_bound=subdomain_best_bound,
            subdomain_relative_gap=subdomain_relative_gap,
            sol_path=sol_path,
        )

    if not state.written:
        _write_unrecorded_terminal_solution(
            handle,
            last_status,
            sol_path,
            solve_domain=last_domain,
            model_num_columns=state.model_num_columns,
        )
    return handle, last_status, state


def _write_unrecorded_terminal_solution(
    handle,
    model_status,
    sol_path: str,
    *,
    solve_domain: str = "original",
    model_num_columns: int | None = None,
) -> None:
    """Write terminal solution when no feasible incumbent was recorded."""
    feasible, _objective, _best_bound, _gap, _primals = _extract_solution_data(
        handle, model_status
    )
    if feasible:
        with _timed_stage("solution_write"):
            _write_solution_v1(
                sol_path,
                model_status=model_status,
                feasible=False,
                objective=None,
                best_bound=None,
                relative_gap=None,
                primals=(),
                solve_domain=solve_domain,
                original_model_verified=False,
                model_num_columns=model_num_columns,
            )
    else:
        _write_solution(
            handle,
            model_status,
            sol_path,
            solve_domain=solve_domain,
            original_model_verified=True,
            model_num_columns=model_num_columns,
        )


def _write_solution(
    handle,
    model_status,
    sol_path: str | None,
    *,
    solve_domain: str = "original",
    original_model_verified: bool = True,
    subdomain_status: str | None = None,
    subdomain_best_bound: float | None = None,
    subdomain_relative_gap: float | None = None,
    model_num_columns: int | None = None,
) -> None:
    """生成 ``HIGHS_SOLUTION_V1`` 内容并写出声明文件；失败抛异常。"""
    if sol_path is None:
        return
    with _timed_stage("solution_write"):
        if (
            solve_domain == "original"
            and original_model_verified
            and subdomain_status is None
            and subdomain_best_bound is None
            and subdomain_relative_gap is None
            and model_num_columns is None
        ):
            _write_text(sol_path, _solution_text(handle, model_status))
        else:
            feasible, objective, best_bound, gap, primals = _extract_solution_data(
                handle, model_status
            )
            _write_solution_v1(
                sol_path,
                model_status=model_status,
                feasible=feasible,
                objective=objective,
                best_bound=best_bound,
                relative_gap=gap,
                primals=primals,
                solve_domain=solve_domain,
                original_model_verified=original_model_verified,
                subdomain_status=subdomain_status,
                subdomain_best_bound=subdomain_best_bound,
                subdomain_relative_gap=subdomain_relative_gap,
                model_num_columns=model_num_columns,
            )


def _extract_solution_data(handle, model_status):
    import highspy

    solution = handle.getSolution()
    info = handle.getInfo()
    feasible = (
        model_status in (highspy.HighsModelStatus.kOptimal, highspy.HighsModelStatus.kTimeLimit)
        and solution.value_valid
        and info.primal_solution_status == highspy.SolutionStatus.kSolutionStatusFeasible
    )
    objective = float(handle.getObjectiveValue()) if feasible else None
    best_bound = gap = None
    if info.mip_node_count >= 0:
        best_bound = info.mip_dual_bound if math.isfinite(info.mip_dual_bound) else None
        gap = info.mip_gap if math.isfinite(info.mip_gap) else None
    elif model_status == highspy.HighsModelStatus.kOptimal and feasible:
        # Optimal LP has no MIP statistics; an optimal MIP may still have a
        # nonzero gap within its configured optimality tolerance.
        best_bound, gap = objective, 0.0
    primals = solution.col_value if feasible else []
    return feasible, objective, best_bound, gap, primals


def _iter_solution_v1_lines(
    *,
    model_status: object,
    feasible: bool,
    objective: float | None,
    best_bound: float | None,
    relative_gap: float | None,
    primals: Sequence[float],
    solve_domain: str = "original",
    original_model_verified: bool = True,
    subdomain_status: str | None = None,
    subdomain_best_bound: float | None = None,
    subdomain_relative_gap: float | None = None,
    model_num_columns: int | None = None,
) -> Iterator[str]:
    if solve_domain not in _SOLVE_DOMAINS:
        raise ValueError(f"非法 solve_domain: {solve_domain!r}")

    def number(value):
        if value is None:
            return "none"
        num = float(value)
        if not math.isfinite(num):
            raise ValueError(f"非有限解数值: {value!r}")
        return repr(num)

    yield "HIGHS_SOLUTION_V1\n"
    yield f"model_status: {model_status}\n"
    yield f"has_feasible_solution: {str(bool(feasible)).lower()}\n"
    yield f"objective_value: {number(objective)}\n"
    yield f"best_bound: {number(best_bound)}\n"
    yield f"relative_gap: {number(relative_gap)}\n"
    yield f"num_columns: {len(primals)}\n"
    if model_num_columns is not None:
        yield f"model_num_columns: {model_num_columns}\n"
    if solve_domain != "original" or not original_model_verified:
        yield f"solve_domain: {solve_domain}\n"
        yield f"original_model_verified: {str(bool(original_model_verified)).lower()}\n"
    if subdomain_status is not None:
        yield f"subdomain_status: {subdomain_status}\n"
    if subdomain_best_bound is not None:
        yield f"subdomain_best_bound: {number(subdomain_best_bound)}\n"
    if subdomain_relative_gap is not None:
        yield f"subdomain_relative_gap: {number(subdomain_relative_gap)}\n"
    yield "primal:\n"
    for index, value in enumerate(primals):
        yield f"{index}: {value!r}\n"


def _format_solution_v1(
    *,
    model_status: object,
    feasible: bool,
    objective: float | None,
    best_bound: float | None,
    relative_gap: float | None,
    primals: Sequence[float],
    solve_domain: str = "original",
    original_model_verified: bool = True,
    subdomain_status: str | None = None,
    subdomain_best_bound: float | None = None,
    subdomain_relative_gap: float | None = None,
    model_num_columns: int | None = None,
) -> str:
    return "".join(
        _iter_solution_v1_lines(
            model_status=model_status,
            feasible=feasible,
            objective=objective,
            best_bound=best_bound,
            relative_gap=relative_gap,
            primals=primals,
            solve_domain=solve_domain,
            original_model_verified=original_model_verified,
            subdomain_status=subdomain_status,
            subdomain_best_bound=subdomain_best_bound,
            subdomain_relative_gap=subdomain_relative_gap,
            model_num_columns=model_num_columns,
        )
    )


def _solution_text(
    handle,
    model_status,
    *,
    solve_domain: str = "original",
    original_model_verified: bool = True,
    subdomain_status: str | None = None,
    subdomain_best_bound: float | None = None,
    subdomain_relative_gap: float | None = None,
) -> str:
    feasible, objective, best_bound, gap, primals = _extract_solution_data(handle, model_status)
    return _format_solution_v1(
        model_status=model_status,
        feasible=feasible,
        objective=objective,
        best_bound=best_bound,
        relative_gap=gap,
        primals=primals,
        solve_domain=solve_domain,
        original_model_verified=original_model_verified,
        subdomain_status=subdomain_status,
        subdomain_best_bound=subdomain_best_bound,
        subdomain_relative_gap=subdomain_relative_gap,
    )


def _parse_solve_args(
    args: list[str],
) -> tuple[str, str, float, int, str, str | None, bool, int | None]:
    if len(args) < 7 or (len(args) - 7) % 2 != 0:
        raise ValueError(f"求解参数须为七项基础参数加可选成对选项，得到 {len(args)} 项")
    mps_path, flag1, sol_path, flag2, limit_text, flag3, seed_text = args[:7]
    _check_relative_path(mps_path, "arguments[0]")
    if flag1 != "--solution_file":
        raise ValueError("arguments[1] 须为 --solution_file")
    _check_relative_path(sol_path, "arguments[2]")
    if flag2 != "--time_limit":
        raise ValueError("arguments[3] 须为 --time_limit")
    time_limit = float(limit_text)
    if not (math.isfinite(time_limit) and time_limit > 0):
        raise ValueError("arguments[4] 须为正有限秒数")
    if flag3 != "--random_seed":
        raise ValueError("arguments[5] 须为 --random_seed")
    seed = int(seed_text, 10)
    if seed < 0:
        raise ValueError("arguments[6] 须为非负整数")

    acceleration_mode = "off"
    acceleration_file: str | None = None
    report_model_columns = False
    threads: int | None = None
    seen: set[str] = set()
    for idx in range(7, len(args), 2):
        flag, value = args[idx], args[idx + 1]
        if flag in seen:
            raise ValueError(f"重复选项: {flag!r}")
        seen.add(flag)
        if flag == "--acceleration_mode":
            if value not in _ACCELERATION_MODES:
                raise ValueError(f"--acceleration_mode 须为 off 或 on_demand_mutex，得到 {value!r}")
            acceleration_mode = value
        elif flag == "--acceleration_file":
            _check_relative_path(value, "--acceleration_file")
            acceleration_file = value
        elif flag == "--report_model_columns":
            if value not in ("true", "false"):
                raise ValueError(f"--report_model_columns 须为 true 或 false，得到 {value!r}")
            report_model_columns = value == "true"
        elif flag == "--threads":
            if not value.isascii() or not value.isdigit():
                raise ValueError(f"--threads 须为正整数，得到 {value!r}")
            threads = int(value, 10)
            if threads <= 0:
                raise ValueError(f"--threads 须为正整数，得到 {value!r}")
        else:
            raise ValueError(f"未知选项: {flag!r}")
    return (
        mps_path,
        sol_path,
        time_limit,
        seed,
        acceleration_mode,
        acceleration_file,
        report_model_columns,
        threads,
    )


def _cmd_solve(args: list[str]) -> int:
    try:
        (
            mps_path,
            sol_path,
            time_limit,
            seed,
            acceleration_mode,
            acceleration_file,
            report_model_columns,
            threads,
        ) = _parse_solve_args(args)
    except ValueError as exc:
        return _fail(str(exc))
    try:
        if acceleration_mode == "off" and not _has_sos1(mps_path):
            handle, model_status = _solve_model(
                mps_path,
                time_limit,
                seed,
                threads=threads,
                initial_solution_path=sol_path,
            )
            model_num_columns = int(handle.getNumCol()) if report_model_columns else None
            _write_solution(
                handle,
                model_status,
                sol_path,
                model_num_columns=model_num_columns,
            )
        else:
            _run_accelerated_solve(
                mps_path,
                sol_path,
                time_limit,
                seed,
                acceleration_mode=acceleration_mode,
                acceleration_file=acceleration_file,
                report_model_columns=report_model_columns,
                threads=threads,
            )
    except Exception as exc:  # 求解链基础设施失败，不伪造输出
        return _fail(f"求解失败: {exc}")
    return 0


def main(argv: list[str]) -> int:
    if argv == ["--version"]:
        return _cmd_version()
    return _cmd_solve(argv)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
