"""`ies.device-data` 1.0.0 连续 step 文件契约（1.9.0 无 device_id 通用多列版）。

契约要点（device-data-csv.md / 1.9.0-S1）：
- 彻底退役 ``# device_id`` 元信息行：共享数据集通过列与物理量纲适配任意设备；
- 允许 1..K 个数据列，每数据列须有 ``# unit.<列>: <单位>`` 声明（由公共单位表识别）；
- 端口绑定列选择（``resolve_device_data_column``）：
  1. 显式 ``column`` 优先精确匹配；
  2. 省略且仅 1 数据列时自动绑定该唯一数据列（无需与端口名一致）；
  3. 省略且多列（>=2）时默认匹配端口 ID ``<iface>``，未命中即诊断。
"""

from __future__ import annotations

import csv
import io
import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from contracts import public_format

from iesplan.core.diagnostics import Diagnostic, make_diag
from iesplan.core.econ_units import convert_value_to_unit
from iesplan.core.timeaxis import RESOLUTIONS
from iesplan.core.units import units_compatible
from iesplan.devices.contracts2 import DeviceModelDocument

SCHEMA_ID = "ies.device-data"
SCHEMA_VERSION = public_format.BUNDLED_CSV_SCHEMAS[SCHEMA_ID]
STEP_COL = "step"
SOURCE_MODES = ("constant", "data_repeat", "data_full", "data_raw")
RESOLUTION_VALUES = tuple(RESOLUTIONS)
MAX_ROWS_PER_DIAG = 5

_REQUIRED_META_KEYS = (
    "schema",
    "schema_version",
    "dataset_id",
    "source_mode",
    "resolution",
)
_OPTIONAL_META_KEYS = frozenset({"point_count", "prepared"})
_ID_RE = re.compile(r"^[a-z0-9]+([._-][a-z0-9]+)*$")
_COL_ID_RE = re.compile(r"^[a-z][a-z0-9_]*$")


def repeat_cycle_lengths(
    resolution: str, *, start_year: int | None = None
) -> tuple[int, int, int]:
    """data_repeat 完整日/周/年固定周期点数（固定 1 日 / 7 日 / 365 日，不做闰年特殊分支）。"""
    _ = start_year
    yearly, _, _ = RESOLUTIONS[resolution]
    day = yearly // 365
    return day, day * 7, yearly


@dataclass(frozen=True, slots=True)
class DeviceData2Meta:
    schema_id: str = SCHEMA_ID
    schema_version: str = SCHEMA_VERSION
    dataset_id: str = ""
    source_mode: str = "data_raw"
    resolution: str = "1h"
    point_count: int | None = None
    prepared: bool = False
    units: dict[str, str] = field(default_factory=dict)
    notes: dict[str, str] = field(default_factory=dict)
    declared_columns: tuple[str, ...] = ()


def _diag(
    code: str,
    params: dict[str, Any],
    *,
    field_name: str = "",
    blocking: bool = True,
    rows: list[int] | None = None,
) -> Diagnostic:
    location: dict[str, Any] = {"object_type": "device_data", "field": field_name}
    if rows:
        location["row"] = rows[:MAX_ROWS_PER_DIAG]
    return make_diag(
        code,
        severity="error" if blocking else "warning",
        blocking=blocking,
        params=params,
        location=location,
    )


def _parse_meta_line(line: str) -> tuple[str, str] | None:
    stripped = line.strip()
    if not stripped.startswith("#"):
        return None
    body = stripped[1:].strip()
    if ":" not in body:
        return None
    key, value = body.split(":", 1)
    return key.strip(), value.strip()


def parse_metadata_v2(text_lines: list[str]) -> tuple[DeviceData2Meta, list[Diagnostic]]:
    raw: dict[str, str] = {}
    units: dict[str, str] = {}
    notes: dict[str, str] = {}
    declared: list[str] = []
    diags: list[Diagnostic] = []
    for line in text_lines:
        item = _parse_meta_line(line)
        if item is None:
            diags.append(_diag("DATA-META-001", {"key": line.strip()}))
            continue
        key, value = item
        if key in raw:
            diags.append(_diag("DATA-META-001", {"key": key}, field_name=key))
            continue
        raw[key] = value
        if key.startswith("unit."):
            column = key[5:]
            if column:
                units[column] = value
                declared.append(column)
            else:
                diags.append(_diag("DATA-META-001", {"key": key}, field_name=key))
        elif key.startswith("note."):
            notes[key[5:]] = value
        elif key not in _REQUIRED_META_KEYS and key not in _OPTIONAL_META_KEYS:
            diags.append(_diag(
                "DATA-META-002",
                {"key": key, "detail": "未知或已退役核心字段（1.9.0 已退役 device_id），请使用 note.*"},
                field_name=key,
            ))

    missing = [key for key in _REQUIRED_META_KEYS if key not in raw]
    for key in missing:
        diags.append(_diag("DATA-META-002", {"key": key}, field_name=key))
    if missing:
        return DeviceData2Meta(units=units, notes=notes), diags

    if raw["schema"] != SCHEMA_ID or raw["schema_version"] != SCHEMA_VERSION:
        diags.append(_diag("DATA-META-003", {
            "schema": raw["schema"], "schema_version": raw["schema_version"],
            "expected": f"{SCHEMA_ID} {SCHEMA_VERSION}",
        }))
    for name, valid, allowed in (
        ("dataset_id", bool(_ID_RE.fullmatch(raw["dataset_id"])), "稳定小写 ID"),
        ("source_mode", raw["source_mode"] in SOURCE_MODES, SOURCE_MODES),
        ("resolution", raw["resolution"] in RESOLUTION_VALUES, RESOLUTION_VALUES),
    ):
        if not valid:
            diags.append(_diag(
                "DATA-META-004", {"field": name, "value": raw[name], "allowed": allowed},
                field_name=name,
            ))

    source_mode = raw["source_mode"]
    prepared_text = raw.get("prepared")
    prepared = prepared_text == "true"
    if prepared_text not in (None, "true", "false"):
        diags.append(_diag(
            "DATA-META-004", {"field": "prepared", "value": prepared_text, "allowed": ("true", "false")},
            field_name="prepared",
        ))
    point_count: int | None = None
    if raw.get("point_count"):
        try:
            point_count = int(raw["point_count"])
        except ValueError:
            pass
        if point_count is None or point_count < 1:
            diags.append(_diag(
                "DATA-META-004",
                {"field": "point_count", "value": raw.get("point_count"), "allowed": "正整数"},
                field_name="point_count",
            ))
    if prepared:
        if point_count is None:
            diags.append(_diag("DATA-META-002", {"key": "point_count"}, field_name="point_count"))
    elif source_mode == "constant":
        diags.append(_diag(
            "DATA-META-011",
            {"column": "", "mode": "constant", "source_mode": source_mode,
             "detail": "constant 只允许预备后的计算文件"},
            field_name="source_mode",
        ))
    elif point_count is not None:
        diags.append(_diag(
            "DATA-META-004",
            {"field": "prepared", "value": prepared_text, "allowed": "点数仅用于 prepared: true"},
            field_name="prepared",
        ))

    return DeviceData2Meta(
        schema_id=raw["schema"],
        schema_version=raw["schema_version"],
        dataset_id=raw["dataset_id"],
        source_mode=source_mode,
        resolution=raw["resolution"],
        point_count=point_count,
        prepared=prepared,
        units=units,
        notes=notes,
        declared_columns=tuple(declared),
    ), diags


def serialize_metadata_v2(meta: DeviceData2Meta, *, column_order: tuple[str, ...] = ()) -> str:
    lines = [
        f"# schema: {meta.schema_id}",
        f"# schema_version: {meta.schema_version}",
        f"# dataset_id: {meta.dataset_id}",
        f"# source_mode: {meta.source_mode}",
        f"# resolution: {meta.resolution}",
    ]
    if meta.prepared:
        lines.append("# prepared: true")
        if meta.point_count is not None:
            lines.append(f"# point_count: {meta.point_count}")
    columns = column_order or meta.declared_columns or tuple(sorted(meta.units))
    for column in columns:
        if column in meta.units:
            lines.append(f"# unit.{column}: {meta.units[column]}")
    for name in sorted(meta.notes):
        lines.append(f"# note.{name}: {meta.notes[name]}")
    return "\n".join(lines) + "\n"


@dataclass(frozen=True, slots=True)
class ParsedDataFile2:
    meta: DeviceData2Meta
    header: tuple[str, ...]
    rows: list[list[str]]
    column_order: tuple[str, ...] = ()


def read_schema_marker(data: bytes) -> tuple[str | None, str | None]:
    """读取文件前导 schema 标记（只看标记，不做完整校验）。"""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None, None
    schema: str | None = None
    version: str | None = None
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if not stripped.startswith("#"):
            break
        body = stripped[1:].strip()
        if ":" not in body:
            continue
        key, _, value = body.partition(":")
        key = key.strip()
        if key == "schema" and schema is None:
            schema = value.strip()
        elif key == "schema_version" and version is None:
            version = value.strip()
    return schema, version


def is_device_data_csv(data: bytes) -> bool:
    """上传字节是否为 ies.device-data 文件（只看 schema 标记，不做完整校验）。"""
    schema, _ = read_schema_marker(data)
    return schema == SCHEMA_ID


def resolve_device_data_column(
    columns: Sequence[str],
    interface_id: str,
    explicit_column: str | None = None,
) -> tuple[str | None, str | None]:
    """按 S1 列匹配规则解析 CSV 数据列。

    Returns ``(column_name, error_reason)``:
    - 显式指定 ``column`` 时精确匹配（不在表头则返回 ``missing_explicit_column``）；
    - 省略且仅 1 个数据列时自动匹配唯一数据列；
    - 省略且 >=2 个数据列时默认匹配 ``interface_id``（未命中则返回 ``missing_default_column``）。
    """
    data_cols = [c for c in columns if c != STEP_COL]
    if not data_cols:
        return None, "no_data_columns"
    if explicit_column is not None:
        if explicit_column in data_cols:
            return explicit_column, None
        return None, "missing_explicit_column"
    if len(data_cols) == 1:
        return data_cols[0], None
    if interface_id in data_cols:
        return interface_id, None
    return None, "missing_default_column"


def parse_data_file_v2(data: bytes) -> tuple[ParsedDataFile2 | None, list[Diagnostic]]:
    diags: list[Diagnostic] = []
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None, [_diag("DATA-DIAL-001", {"detail": "文件无法按 UTF-8 解码"})]
    if text.startswith("\ufeff"):
        text = text.lstrip("\ufeff")
        diags.append(_diag("DATA-DIAL-001", {"detail": "文件含 UTF-8 BOM"}, blocking=False))
    if "\r" in text:
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        diags.append(_diag("DATA-DIAL-001", {"detail": "文件使用非 LF 换行"}, blocking=False))
    lines = text.split("\n")
    meta_lines: list[str] = []
    header_index: int | None = None
    for index, line in enumerate(lines):
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            meta_lines.append(line)
            continue
        header_index = index
        break
    if header_index is None:
        return None, diags + [_diag("DATA-DIAL-001", {"detail": "文件缺少 CSV 表头"})]
    meta, meta_diags = parse_metadata_v2(meta_lines)
    diags.extend(meta_diags)
    try:
        header = next(csv.reader([lines[header_index]]))
    except csv.Error as exc:
        return None, diags + [_diag("DATA-DIAL-001", {"detail": f"CSV 表头错误: {exc}"})]
    normalized = tuple(cell.strip().lower() for cell in header)
    if not normalized or normalized[0] != STEP_COL:
        diags.append(_diag("DATA-COL-005", {"column": STEP_COL}, field_name=STEP_COL))
    for name in set(normalized):
        if normalized.count(name) > 1:
            diags.append(_diag("DATA-COL-004", {"column": name}, field_name=name))
    data_cols = [c for c in normalized[1:]]
    if not data_cols:
        diags.append(_diag("DATA-DIAL-001", {"detail": "至少需要一个数据列"}))
    for col in data_cols:
        if not _COL_ID_RE.fullmatch(col):
            diags.append(_diag(
                "DATA-COL-005",
                {"column": col, "expected": "snake_case 列标识符 ^[a-z][a-z0-9_]*$"},
                field_name=col,
            ))
        u = meta.units.get(col)
        if u is not None:
            try:
                public_format.parse_public_unit_tokens(u.strip())
            except public_format.PublicFormatError:
                diags.append(_diag(
                    "DATA-COL-006",
                    {"column": col, "actual": u, "expected": "有效已知单位"},
                    field_name=col,
                ))
    for extra_col in sorted(set(meta.units) - set(data_cols)):
        diags.append(_diag(
            "DATA-META-002",
            {"key": f"unit.{extra_col}", "detail": f"声明了不存在数据列的单位 unit.{extra_col}"},
            field_name=f"unit.{extra_col}",
        ))
    rows: list[list[str]] = []
    try:
        reader = csv.reader(io.StringIO("\n".join(lines[header_index + 1:])))
        for row_no, row in enumerate(reader, start=header_index + 2):
            if not row or all(not cell.strip() for cell in row):
                continue
            if row[0].lstrip().startswith("#"):
                diags.append(_diag("DATA-DIAL-001", {"detail": "数据区不允许注释"}, rows=[row_no]))
                continue
            if len(row) != len(normalized):
                diags.append(_diag(
                    "DATA-DIAL-001", {"detail": f"行字段数 {len(row)} 与表头 {len(normalized)} 不一致"},
                    rows=[row_no],
                ))
                continue
            rows.append(row)
    except csv.Error as exc:
        diags.append(_diag("DATA-DIAL-001", {"detail": f"CSV 结构错误: {exc}"}))
    if not rows:
        diags.append(_diag("DATA-DIAL-001", {"detail": "正式数据文件至少需要一行"}))
    if any(diag.blocking for diag in diags):
        return None, diags
    return ParsedDataFile2(meta, normalized, rows), diags


@dataclass(frozen=True, slots=True)
class DeviceData2Result:
    meta: DeviceData2Meta
    column_order: tuple[str, ...]
    rows: list[dict[str, Any]]
    steps: list[int]
    transformations: tuple[str, ...]
    diagnostics: list[Diagnostic]

    def canonical_csv_bytes(self) -> bytes:
        return canonical_table_bytes_v2(self.steps, self.column_order, self.rows, meta=self.meta)


def canonical_table_bytes_v2(
    steps: list[int], columns: tuple[str, ...], rows: list[dict[str, Any]], *, meta: DeviceData2Meta,
) -> bytes:
    data_columns = tuple(column for column in columns if column != STEP_COL)
    output = io.StringIO(newline="")
    output.write(serialize_metadata_v2(meta, column_order=data_columns))
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow((STEP_COL,) + data_columns)
    for index, step in enumerate(steps):
        row = rows[index] if index < len(rows) else {}
        writer.writerow([step] + [
            "" if row.get(column) is None else repr(float(row[column])) for column in data_columns
        ])
    return output.getvalue().encode("utf-8")


def _parse_step(value: str) -> int | None:
    stripped = value.strip()
    return int(stripped) if re.fullmatch(r"0|[1-9][0-9]*", stripped) else None


def _parse_number(value: str) -> float | None:
    try:
        number = float(value)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def check_device_data_row_count(
    meta: DeviceData2Meta,
    row_count: int,
    *,
    baseline_start_year: int | None = None,
    expected_horizon: int | None = None,
) -> Diagnostic | None:
    """Check a parsed file's declared point count, complete repeat cycle, or full horizon."""
    _ = baseline_start_year
    if meta.prepared:
        if meta.point_count is not None and row_count != meta.point_count:
            return _diag(
                "DATA-STEP-004", {"expected": meta.point_count, "actual": row_count}, field_name=STEP_COL,
            )
    elif meta.source_mode == "data_repeat":
        day, week, year_365 = repeat_cycle_lengths(meta.resolution)
        if row_count not in (day, week, year_365):
            return _diag(
                "DATA-STEP-006",
                {
                    "expected": f"完整日 {day} / 完整周 {week} / 完整年 {year_365}",
                    "actual": row_count,
                    "resolution": meta.resolution,
                },
                field_name=STEP_COL,
            )
    elif meta.source_mode == "data_full" and expected_horizon is not None:
        if row_count != expected_horizon:
            return _diag(
                "DATA-STEP-004",
                {"expected": expected_horizon, "actual": row_count},
                field_name=STEP_COL,
            )
    return None


def _resolve_iface_range(
    document: DeviceModelDocument, iface_id: str
) -> tuple[float | None, float | None]:
    iface = document.interfaces[iface_id]
    lo = iface.minimum
    hi = iface.maximum
    if lo is None and iface.minimum_property_ref:
        prop = document.properties.get(iface.minimum_property_ref)
        if prop is not None and isinstance(prop.value, (int, float)) and not isinstance(prop.value, bool):
            lo = float(prop.value)
    if hi is None and iface.maximum_property_ref:
        prop = document.properties.get(iface.maximum_property_ref)
        if prop is not None and isinstance(prop.value, (int, float)) and not isinstance(prop.value, bool):
            hi = float(prop.value)
    return lo, hi


def canonicalize_device_data_v2(
    data: bytes,
    document: DeviceModelDocument | None = None,
    *,
    expected_rows: int | None = None,
    expected_interfaces: list[str] | None = None,
    baseline_resolution: str | None = None,
    baseline_start_year: int | None = None,
    baseline_operation_years: int | None = None,
    column_bindings: Mapping[str, str | None] | None = None,
) -> DeviceData2Result:
    """解析、校验并规范化无 device_id 设备数据 CSV。

    - ``document is None``：独立校验全部数据列的 ``unit.<col>``、步序与有限数值。
    - ``document is not None``：按 ``column_bindings`` / ``expected_interfaces`` 解析列绑定，
      校验量纲兼容性并换算至端口单位后核对 ``valid_range``。
    """
    parsed, diags = parse_data_file_v2(data)
    if parsed is None:
        return DeviceData2Result(DeviceData2Meta(), (STEP_COL,), [], [], (), diags)
    meta = parsed.meta
    file_columns = list(parsed.header[1:])

    # interface -> column mapping when binding against a device document
    iface_to_col: dict[str, str] = {}
    if document is not None:
        if expected_interfaces is not None:
            target_ifaces = [
                iid for iid in expected_interfaces
                if iid in document.interfaces and document.interfaces[iid].type == "predefined"
            ]
        elif column_bindings is not None:
            target_ifaces = [
                iid for iid in column_bindings
                if iid in document.interfaces and document.interfaces[iid].type == "predefined"
            ]
        else:
            predefined_ifaces = [
                iid for iid, iface in document.interfaces.items() if iface.type == "predefined"
            ]
            target_ifaces = [iid for iid in predefined_ifaces if iid in file_columns]
            if not target_ifaces and file_columns:
                if len(file_columns) == 1:
                    target_ifaces = predefined_ifaces if len(predefined_ifaces) == 1 else []
                else:
                    # 兜底：存在预定义端口但多列不匹配时仍逐端口报错
                    target_ifaces = predefined_ifaces

        for iid in target_ifaces:
            explicit = (column_bindings or {}).get(iid)
            col_name, reason = resolve_device_data_column(file_columns, iid, explicit)
            if col_name is None:
                code = "DATA-COL-005"
                diags.append(_diag(
                    code,
                    {"column": explicit or iid, "interface": iid, "reason": reason},
                    field_name=explicit or iid,
                ))
            else:
                iface_to_col[iid] = col_name

    # 所有数据列均需声明 unit.<col>
    for column in file_columns:
        declared_unit = meta.units.get(column)
        if declared_unit is None:
            diags.append(_diag("DATA-COL-007", {"column": column}, field_name=column))

    if document is not None:
        for iid, col_name in iface_to_col.items():
            declared_unit = meta.units.get(col_name)
            if declared_unit is None:
                continue
            target_unit = document.interfaces[iid].unit
            if not units_compatible(declared_unit, target_unit):
                diags.append(_diag(
                    "DATA-COL-006",
                    {"column": col_name, "interface": iid, "actual": declared_unit, "expected": target_unit},
                    field_name=col_name,
                ))

    steps: list[int] = []
    rows_out: list[dict[str, Any]] = []
    col_indices = {col: parsed.header.index(col) for col in file_columns}
    for row_no, row in enumerate(parsed.rows, start=1):
        step = _parse_step(row[0])
        if step is None:
            diags.append(_diag("DATA-STEP-001", {"value": row[0]}, field_name=STEP_COL, rows=[row_no]))
        else:
            steps.append(step)
        values: dict[str, Any] = {}
        for column in file_columns:
            value = row[col_indices[column]].strip()
            if not value:
                diags.append(_diag("DATA-VAL-002", {"column": column}, field_name=column, rows=[row_no]))
                values[column] = None
                continue
            number = _parse_number(value)
            if number is None:
                diags.append(_diag(
                    "DATA-VAL-001", {"column": column, "value": value}, field_name=column, rows=[row_no],
                ))
                values[column] = None
                continue
            values[column] = number
            if document is not None:
                for iid, bound_col in iface_to_col.items():
                    if bound_col != column:
                        continue
                    declared_unit = meta.units.get(column)
                    if not declared_unit:
                        continue
                    target_unit = document.interfaces[iid].unit
                    if not units_compatible(declared_unit, target_unit):
                        continue
                    converted = convert_value_to_unit(
                        number, declared_unit, target_unit, resolution=meta.resolution,
                    )
                    lo, hi = _resolve_iface_range(document, iid)
                    if (lo is not None and converted < lo) or (hi is not None and converted > hi):
                        diags.append(_diag(
                            "DATA-VAL-001",
                            {"column": column, "interface": iid, "value": converted,
                             "minimum": lo, "maximum": hi},
                            field_name=column,
                            rows=[row_no],
                        ))
        rows_out.append(values)

    if len(steps) == len(parsed.rows):
        bad_order = [index + 2 for index in range(len(steps) - 1) if steps[index + 1] <= steps[index]]
        if bad_order:
            diags.append(_diag(
                "DATA-STEP-002", {"detail": "step 必须严格递增且不重复"},
                field_name=STEP_COL, rows=bad_order,
            ))
        if not meta.prepared:
            if steps != list(range(len(steps))):
                diags.append(_diag(
                    "DATA-STEP-005", {"expected": "0..N-1 连续递增",
                                      "actual_start": steps[0] if steps else None,
                                      "actual_end": steps[-1] if steps else None}, field_name=STEP_COL,
                ))
            if baseline_resolution is not None and meta.resolution != baseline_resolution:
                diags.append(_diag(
                    "DATA-META-004",
                    {"field": "resolution", "value": meta.resolution, "allowed": baseline_resolution},
                    field_name="resolution",
                ))
        if meta.prepared:
            if steps != list(range(len(steps))):
                diags.append(_diag(
                    "DATA-STEP-003", {"expected": "0..point_count-1",
                                      "actual_start": steps[0], "actual_end": steps[-1]}, field_name=STEP_COL,
                ))
        expected_horizon: int | None = None
        if (
            not meta.prepared
            and meta.source_mode == "data_full"
            and baseline_start_year is not None
            and baseline_operation_years is not None
            and meta.resolution in RESOLUTIONS
        ):
            from iesplan.core.contracts.baseline import horizon_point_count

            expected_horizon = horizon_point_count(
                meta.resolution, baseline_start_year, baseline_operation_years
            )
        count_diag = check_device_data_row_count(
            meta,
            len(steps),
            baseline_start_year=baseline_start_year,
            expected_horizon=expected_horizon,
        )
        if count_diag is not None:
            diags.append(count_diag)
        if expected_rows is not None and len(steps) != expected_rows:
            diags.append(_diag(
                "DATA-STEP-004", {"expected": expected_rows, "actual": len(steps)}, field_name=STEP_COL,
            ))

    column_order = (STEP_COL,) + tuple(file_columns)
    transformations = ("steps_validated", "units_declared", "values_checked")
    return DeviceData2Result(meta, column_order, rows_out, steps, transformations, diags)


def build_data_quality_report_v2(result: DeviceData2Result) -> dict[str, Any]:
    return {
        "schema": result.meta.schema_id,
        "schema_version": result.meta.schema_version,
        "dataset_id": result.meta.dataset_id,
        "source_mode": result.meta.source_mode,
        "resolution": result.meta.resolution,
        "prepared": result.meta.prepared,
        "point_count": result.meta.point_count,
        "row_count": len(result.rows),
        "column_order": list(result.column_order),
        "has_blocking_errors": any(diag.blocking for diag in result.diagnostics),
        "transformations": list(result.transformations),
        "diagnostics": [diag.to_dict() for diag in result.diagnostics],
    }


def summary_json_v2(result: DeviceData2Result) -> str:
    return json.dumps(
        build_data_quality_report_v2(result), ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    )


@dataclass(frozen=True, slots=True)
class PendingDataFile:
    dataset_id: str
    source_mode: str
    resolution: str
    prepared: bool
    point_count: int | None
    row_count: int
    column_order: tuple[str, ...]


def pending_from_result(result: DeviceData2Result) -> PendingDataFile | None:
    if any(diag.blocking for diag in result.diagnostics):
        return None
    return PendingDataFile(
        dataset_id=result.meta.dataset_id,
        source_mode=result.meta.source_mode,
        resolution=result.meta.resolution,
        prepared=result.meta.prepared,
        point_count=result.meta.point_count,
        row_count=len(result.rows),
        column_order=result.column_order,
    )


__all__ = [
    "SCHEMA_ID",
    "SCHEMA_VERSION",
    "STEP_COL",
    "DeviceData2Meta",
    "ParsedDataFile2",
    "DeviceData2Result",
    "PendingDataFile",
    "parse_metadata_v2",
    "serialize_metadata_v2",
    "parse_data_file_v2",
    "is_device_data_csv",
    "read_schema_marker",
    "resolve_device_data_column",
    "repeat_cycle_lengths",
    "canonical_table_bytes_v2",
    "check_device_data_row_count",
    "canonicalize_device_data_v2",
    "build_data_quality_report_v2",
    "summary_json_v2",
    "pending_from_result",
]
