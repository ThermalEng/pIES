"""确定性 free-format MPS writer(0.8f-B)。

只序列化已完成的数值矩阵或小型 ``LinearModel``，不重读装配，不做业务修补。
同一模型逐字节相同：ROWS 先目标后约束（模型已稳定排序），
COLUMNS 按变量名顺序（模型已稳定排序），RHS/BOUNDS 同序，
数字一律 ``repr`` 最短往返。

按记录产生有界字节块；显式请求全文时复用同一writer。MPS无法承载
目标常数项，全文入口返回 ``(文本, 目标偏移量)``，偏移量不影响最优解，
后续ResultAdapter加回。目标方向经标准OBJSENSE节表达。
"""

from __future__ import annotations

from collections.abc import Iterator

from .linear import LinearModel
from .matrix import ColumnEntries, SparseModel
from .normalized_input import ComputationUnavailableError, StopProbe, read_stop_reason

#: 目标行名 / RHS 集名 / BOUNDS 集名 / 模型名（固定，保确定性）。
_OBJECTIVE_ROW = "OBJ"
_RHS_NAME = "RHS1"
_BOUND_NAME = "BND1"
_MODEL_NAME = "IES_MILP"

_SENSE_ROWS = {"eq": "E", "le": "L", "ge": "G"}

_CHUNK_BYTES = 65_536

__all__ = ["iter_mps_chunks", "write_mps"]


def _num(value: float) -> str:
    """确定性数字格式（最短往返；-0.0 已在降级期归一）。"""
    return repr(float(value))


def _mps_records(model: SparseModel, stop: StopProbe | None) -> Iterator[str]:
    """依次产生当前模型的记录，不保留全量文本行。"""
    def checkpoint() -> None:
        reason = read_stop_reason(stop)
        if reason is not None:
            raise ComputationUnavailableError("MPS 生成已停止", reason=reason)

    checkpoint()
    yield f"NAME          {_MODEL_NAME}"
    if model.sos1:
        yield "* PIES_SOS1"
    yield "ROWS"
    yield f" N  {_OBJECTIVE_ROW}"
    rows = model.rows
    r_names = rows.names.fast_seq()
    r_ids = rows.row_ids
    r_senses = rows.data.senses
    sense_chars = ("E", "L", "G")
    row_order = model.row_order
    col_order = model.column_order
    for index, declaration in enumerate(row_order):
        if stop is not None and (index & 127) == 0:
            checkpoint()
        yield f" {sense_chars[r_senses[r_ids[declaration]]]}  {r_names[declaration]}"
    yield "COLUMNS"
    columns = ColumnEntries(model, checkpoint)
    c_offsets = columns.offsets
    c_rows = columns.rows
    c_values = columns.values
    col_names = model.columns.symbols.names
    col_slots = model.columns.slots
    col_lower = model.columns.lower
    col_upper = model.columns.upper
    col_kinds = model.columns.kinds
    in_integer = False
    for var_index, declaration in enumerate(col_order):
        if stop is not None and (var_index & 127) == 0:
            checkpoint()
        name = col_names[col_slots[declaration]]
        lo = col_lower[declaration]
        hi = col_upper[declaration]
        general_integer = bool(col_kinds[declaration]) and not (
            lo == 0.0 and hi == 1.0
        )
        if general_integer and not in_integer:
            yield "    INTORG    'MARKER'                 'INTORG'"
            in_integer = True
        elif not general_integer and in_integer:
            yield "    INTEND    'MARKER'                 'INTEND'"
            in_integer = False
        start, end = c_offsets[var_index], c_offsets[var_index + 1]
        if start == end:
            # A coefficient-free variable still owns its explicit solver slot.
            yield f"    {name}  {_OBJECTIVE_ROW}  0.0"
        for index in range(start, end, 2):
            r0 = c_rows[index]
            rn0 = _OBJECTIVE_ROW if r0 == -1 else r_names[r0]
            v0 = c_values[index]
            if index + 1 < end:
                r1 = c_rows[index + 1]
                rn1 = _OBJECTIVE_ROW if r1 == -1 else r_names[r1]
                v1 = c_values[index + 1]
                yield f"    {name}  {rn0}  {v0!r}  {rn1}  {v1!r}"
            else:
                yield f"    {name}  {rn0}  {v0!r}"
    if in_integer:
        yield "    INTEND    'MARKER'                 'INTEND'"
    yield "RHS"
    r_rhs = rows.rhs
    r_consts = rows.constants
    for index, declaration in enumerate(row_order):
        if stop is not None and (index & 127) == 0:
            checkpoint()
        rhs = r_rhs[declaration] - r_consts[declaration]
        if rhs != 0:
            yield f"    {_RHS_NAME}  {r_names[declaration]}  {rhs!r}"
    yield "BOUNDS"
    for index, declaration in enumerate(col_order):
        if stop is not None and (index & 127) == 0:
            checkpoint()
        name = col_names[col_slots[declaration]]
        lo = col_lower[declaration]
        hi = col_upper[declaration]
        if col_kinds[declaration] and lo == 0.0 and hi == 1.0:
            yield f" BV       {_BOUND_NAME}  {name}"
            continue
        has_lo = lo == lo
        has_hi = hi == hi
        if not has_lo and not has_hi:
            yield f" FR       {_BOUND_NAME}  {name}"
            continue
        if has_lo and has_hi and lo == hi:
            yield f" FX       {_BOUND_NAME}  {name}  {lo!r}"
            continue
        if not has_lo:
            # 无下界即 -inf：有限上界须用 MI+UP 表达。FR+UP 会被 HiGHS
            # 判“BOUNDS 重复定义”丢弃 UP 行导致上界丢失（已实证）。
            yield f" MI       {_BOUND_NAME}  {name}"
            if hi != 0:
                yield f" UP       {_BOUND_NAME}  {name}  {hi!r}"
            continue
        yield f" LO       {_BOUND_NAME}  {name}  {lo!r}"
        if has_hi:
            yield f" UP       {_BOUND_NAME}  {name}  {hi!r}"
    if model.sos1:
        yield "SOS"
        for name, x, y in model.sos1:
            yield f" S1 {name}"
            yield f"    {x}  1"
            yield f"    {y}  2"
    yield "OBJSENSE"
    yield " MAX" if model.sense == "maximize" else " MIN"
    yield "ENDATA"


def iter_mps_chunks(
    model: LinearModel | SparseModel, *, stop: StopProbe | None = None,
) -> Iterator[bytes]:
    """按既定行列顺序产生至多64KiB的UTF-8块，不建立全量文本或字节。

    每次迭代独立建立同一数值矩阵的紧凑列方向索引；不修改模型，也不
    持有文件句柄、路径或存储依赖。UTF-8字符可跨块，拼接字节与原格式一致。
    """
    if isinstance(model, LinearModel):
        model = SparseModel.from_public(model)
    buffer = bytearray()
    lines: list[str] = []
    approx_len = 0
    for record in _mps_records(model, stop):
        lines.append(record)
        approx_len += len(record) + 1
        if approx_len >= _CHUNK_BYTES:
            buffer.extend(("\n".join(lines) + "\n").encode("utf-8"))
            lines.clear()
            approx_len = 0
            while len(buffer) >= _CHUNK_BYTES:
                yield bytes(buffer[:_CHUNK_BYTES])
                del buffer[:_CHUNK_BYTES]
    if lines:
        buffer.extend(("\n".join(lines) + "\n").encode("utf-8"))
        lines.clear()
    while len(buffer) >= _CHUNK_BYTES:
        yield bytes(buffer[:_CHUNK_BYTES])
        del buffer[:_CHUNK_BYTES]
    if buffer:
        yield bytes(buffer)


def write_mps(
    model: LinearModel | SparseModel, *, stop: StopProbe | None = None,
) -> tuple[str, float]:
    """显式请求完整文本时汇集同一分块writer，并返回目标偏移量。

    分块消费者直接使用iter_mps_chunks；本函数不是另一套MPS实现。
    """
    if isinstance(model, LinearModel):
        model = SparseModel.from_public(model)
    text = b"".join(iter_mps_chunks(model, stop=stop)).decode("utf-8")
    return text, float(model.objective.constant)
