"""EPW (EnergyPlus Weather) 文件上传前置解析与转换器。

职责边界（Slice 3.1 / 宪法 §7.5）：
- 仅在数据集上传边界将 `.epw` 气象文件显式解析并物化为标准 ``ies.device-data@1.0.0``
  （``source_mode: data_raw``）连续 ``step`` CSV，不修改 ``ies.data-generator-input@1.0.0``；
- 显式完成时区对齐（EPW 当地标准时 hour-ending 1..24 严格映射为无时区连续 ``step = 0..N-1``）；
- 提取站点名称、WMO 编号、经纬度、海拔、时区偏移、测风高度、辐照度口径与资料年份写入
  ``# note.*`` 注释头，供下游风光数据生成器与前端数据集预览直接消费。
"""

from __future__ import annotations

import csv
import io
import math
import re
from dataclasses import dataclass

from iesplan.core.diagnostics import SEVERITY_ERROR, make_diag
from iesplan.dataset.contracts import DataValidationError
from iesplan.devices.datacontract import DeviceData2Meta, canonical_table_bytes_v2

_RECORDS_PER_HOUR_TO_RES: dict[int, str] = {
    1: "1h",
    2: "30min",
    4: "15min",
}
_ANEMOMETER_HEIGHT_RE = re.compile(
    r"(?:anemometer|wind\s*sensor|wind\s*height|测风高度)[^0-9]{0,24}(\d+(?:\.\d+)?)\s*m\b",
    re.IGNORECASE,
)
_SAFE_DATASET_ID_RE = re.compile(r"[^a-z0-9._-]+")
_EPW_TEMP_MISSING = 99.9
_EPW_RAD_MISSING = 9999.0
_EPW_WIND_MISSING = 999.0


@dataclass(frozen=True, slots=True)
class EpwLocation:
    city: str
    state: str
    country: str
    source: str
    wmo: str
    latitude_deg: float
    longitude_deg: float
    timezone_utc_offset_h: float
    elevation_m: float


def _epw_error(code: str, field: str, params: dict, *, row: int | None = None) -> DataValidationError:
    location: dict = {"object_type": "device_data", "field": field}
    if row is not None:
        location["row"] = [row]
    return DataValidationError(
        [
            make_diag(
                code,
                severity=SEVERITY_ERROR,
                blocking=True,
                params=params,
                location=location,
            )
        ]
    )


def _decode_epw_text(data: bytes) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("latin-1")


def is_epw_file(data: bytes, filename: str | None = None) -> bool:
    """判断上传文件是否为 EnergyPlus Weather (.epw) 文件。"""
    if filename and filename.strip().lower().endswith(".epw"):
        return True
    head = data[:512]
    try:
        text = head.decode("utf-8-sig", errors="ignore")
    except Exception:
        return False
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        return stripped.upper().startswith("LOCATION,")
    return False


def _parse_float(raw: str, *, field: str, row: int | None = None) -> float:
    text = raw.strip()
    try:
        val = float(text)
    except ValueError as exc:
        raise _epw_error(
            "DATA-VAL-002",
            field,
            {"column": field, "detail": f"EPW 字段 {field} 非有限数值: {text!r}"},
            row=row,
        ) from exc
    if not math.isfinite(val):
        raise _epw_error(
            "DATA-VAL-002",
            field,
            {"column": field, "detail": f"EPW 字段 {field} 非有限数值: {text!r}"},
            row=row,
        )
    return val


def _parse_location(row: list[str]) -> EpwLocation:
    if len(row) < 10 or row[0].strip().upper() != "LOCATION":
        raise _epw_error(
            "DATA-META-001",
            "location",
            {"key": "LOCATION", "detail": "EPW 第 1 行必须为标准 10 列 LOCATION 头"},
        )
    lat = _parse_float(row[6], field="latitude_deg", row=1)
    lon = _parse_float(row[7], field="longitude_deg", row=1)
    tz = _parse_float(row[8], field="timezone_utc_offset_h", row=1)
    elev = _parse_float(row[9], field="elevation_m", row=1)
    if not (-90.0 <= lat <= 90.0):
        raise _epw_error(
            "DATA-META-004",
            "latitude_deg",
            {"field": "latitude_deg", "value": lat, "allowed": "[-90, 90]"},
        )
    if not (-180.0 <= lon <= 180.0):
        raise _epw_error(
            "DATA-META-004",
            "longitude_deg",
            {"field": "longitude_deg", "value": lon, "allowed": "[-180, 180]"},
        )
    if not (-12.0 <= tz <= 14.0):
        raise _epw_error(
            "DATA-META-004",
            "timezone_utc_offset_h",
            {"field": "timezone_utc_offset_h", "value": tz, "allowed": "[-12, 14]"},
        )
    return EpwLocation(
        city=row[1].strip(),
        state=row[2].strip(),
        country=row[3].strip(),
        source=row[4].strip(),
        wmo=row[5].strip(),
        latitude_deg=lat,
        longitude_deg=lon,
        timezone_utc_offset_h=tz,
        elevation_m=elev,
    )


def _parse_data_periods(row: list[str]) -> tuple[int, str]:
    if len(row) < 3 or row[0].strip().upper() != "DATA PERIODS":
        raise _epw_error(
            "DATA-META-001",
            "data_periods",
            {"key": "DATA PERIODS", "detail": "EPW 第 8 行必须为标准 DATA PERIODS 头"},
        )
    try:
        records_per_hour = int(row[2].strip())
    except ValueError as exc:
        raise _epw_error(
            "DATA-META-004",
            "resolution",
            {"field": "records_per_hour", "value": row[2].strip(), "allowed": (1, 2, 4)},
        ) from exc
    resolution = _RECORDS_PER_HOUR_TO_RES.get(records_per_hour)
    if resolution is None:
        raise _epw_error(
            "DATA-META-004",
            "resolution",
            {"field": "records_per_hour", "value": records_per_hour, "allowed": (1, 2, 4)},
        )
    return records_per_hour, resolution


def _extract_anemometer_height(header_lines: list[str]) -> tuple[float, str]:
    for line in header_lines:
        match = _ANEMOMETER_HEIGHT_RE.search(line)
        if match:
            try:
                height = float(match.group(1))
                if 1.0 <= height <= 250.0:
                    return height, "parsed_from_epw_comments"
            except ValueError:
                continue
    return 10.0, "epw_standard_default"


def _sanitize_dataset_id(raw: str) -> str:
    cleaned = _SAFE_DATASET_ID_RE.sub("_", raw.strip().lower()).strip("._-")
    return cleaned or "epw_weather"


def convert_epw_to_device_data_csv(
    data: bytes,
    *,
    dataset_id: str,
    expected_resolution: str,
) -> bytes:
    """将 EPW 气象文件转换为标准 ``ies.device-data@1.0.0`` (``data_raw``) CSV 字节。

    输出列：
    - ``ghi`` (``W/m²``): 水平面总辐照度（由 EPW 每步 Wh/m² 按步长换算为平均 W/m²）
    - ``dni`` (``W/m²``): 法向直接辐照度
    - ``dhi`` (``W/m²``): 水平面散射辐照度
    - ``dry_bulb_temp`` (``C``): 干球环境温度（°C）
    - ``wind_speed_ms`` (``1``): 测风高度风速数值（m/s，口径写入 ``# note.*``）
    """
    text = _decode_epw_text(data)
    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) < 9:
        raise _epw_error(
            "DATA-DIAL-001",
            "epw",
            {"detail": "EPW 文件至少包含 8 行标准头与 1 行气象数据"},
        )

    header_rows = list(csv.reader(io.StringIO("\n".join(lines[:8]))))
    loc = _parse_location(header_rows[0])
    records_per_hour, resolution = _parse_data_periods(header_rows[7])
    if resolution != expected_resolution:
        raise _epw_error(
            "DATA-META-004",
            "resolution",
            {"field": "resolution", "value": resolution, "allowed": (expected_resolution,)},
        )

    anemometer_height_m, anemometer_basis = _extract_anemometer_height(lines[1:7])

    data_reader = csv.reader(io.StringIO("\n".join(lines[8:])))
    numeric_rows: list[dict[str, float]] = []
    years: set[int] = set()
    first_stamp: str | None = None
    last_stamp: str | None = None

    for idx, row in enumerate(data_reader, start=9):
        if not row or all(not cell.strip() for cell in row):
            continue
        if len(row) < 22:
            raise _epw_error(
                "DATA-DIAL-001",
                "epw",
                {"detail": f"EPW 第 {idx} 行列数不足 22 列（实际 {len(row)} 列）"},
                row=idx,
            )
        try:
            year = int(row[0].strip())
            month = int(row[1].strip())
            day = int(row[2].strip())
            hour = int(row[3].strip())
            minute = int(row[4].strip()) if row[4].strip() else 0
        except ValueError as exc:
            raise _epw_error(
                "DATA-STEP-001",
                "timestamp",
                {"value": ",".join(row[:5]), "detail": f"EPW 第 {idx} 行日期时间字段非法"},
                row=idx,
            ) from exc
        if not (1 <= month <= 12 and 1 <= day <= 31 and 1 <= hour <= 24 and 0 <= minute <= 60):
            raise _epw_error(
                "DATA-STEP-001",
                "timestamp",
                {"value": f"{year}-{month:02d}-{day:02d} {hour:02d}:{minute:02d}"},
                row=idx,
            )
        years.add(year)
        stamp = f"{year:04d}-{month:02d}-{day:02d}H{hour:02d}:{minute:02d}"
        if first_stamp is None:
            first_stamp = stamp
        last_stamp = stamp

        dry_bulb = _parse_float(row[6], field="dry_bulb_temp", row=idx)
        ghi_wh = _parse_float(row[13], field="ghi", row=idx)
        dni_wh = _parse_float(row[14], field="dni", row=idx)
        dhi_wh = _parse_float(row[15], field="dhi", row=idx)
        wind_ms = _parse_float(row[21], field="wind_speed_ms", row=idx)

        if abs(dry_bulb - _EPW_TEMP_MISSING) < 1e-6:
            raise _epw_error("DATA-VAL-002", "dry_bulb_temp", {"column": "dry_bulb_temp"}, row=idx)
        if ghi_wh >= _EPW_RAD_MISSING or dni_wh >= _EPW_RAD_MISSING or dhi_wh >= _EPW_RAD_MISSING:
            raise _epw_error("DATA-VAL-002", "ghi", {"column": "ghi"}, row=idx)
        if wind_ms >= _EPW_WIND_MISSING:
            raise _epw_error("DATA-VAL-002", "wind_speed_ms", {"column": "wind_speed_ms"}, row=idx)

        numeric_rows.append(
            {
                "ghi": max(0.0, ghi_wh * records_per_hour),
                "dni": max(0.0, dni_wh * records_per_hour),
                "dhi": max(0.0, dhi_wh * records_per_hour),
                "dry_bulb_temp": dry_bulb,
                "wind_speed_ms": max(0.0, wind_ms),
            }
        )

    if not numeric_rows:
        raise _epw_error(
            "DATA-DIAL-001",
            "epw",
            {"detail": "EPW 文件未包含任何有效气象数据行"},
        )

    station_parts = [part for part in (loc.city, loc.state, loc.country) if part]
    station_name = ", ".join(station_parts) if station_parts else "unknown"
    year_summary = (
        f"{min(years)}" if len(years) == 1 else f"{min(years)}-{max(years)} ({len(years)} years)"
    )

    notes: dict[str, str] = {
        "source_format": "epw",
        "station_name": station_name,
        "latitude_deg": f"{loc.latitude_deg:.4f}",
        "longitude_deg": f"{loc.longitude_deg:.4f}",
        "elevation_m": f"{loc.elevation_m:.1f}",
        "timezone_utc_offset_h": f"{loc.timezone_utc_offset_h:+.2f}",
        "timezone_alignment": (
            f"EPW local standard time (UTC{loc.timezone_utc_offset_h:+.2f}, hour-ending 1..24) "
            f"aligned to timezone-free continuous step 0..{len(numeric_rows) - 1} "
            f"({first_stamp} -> {last_stamp})"
        ),
        "anemometer_height_m": f"{anemometer_height_m:.1f} ({anemometer_basis})",
        "irradiance_basis": "EPW Wh/m2 per step converted to mean W/m2 (ghi, dni, dhi)",
        "wind_speed_unit": "m/s (stored as dimensionless 1 in wind_speed_ms)",
        "data_years": year_summary,
    }
    if loc.wmo:
        notes["station_wmo"] = loc.wmo
    if loc.source:
        notes["station_source"] = loc.source

    columns = ("ghi", "dni", "dhi", "dry_bulb_temp", "wind_speed_ms")
    meta = DeviceData2Meta(
        dataset_id=_sanitize_dataset_id(dataset_id),
        source_mode="data_raw",
        resolution=resolution,
        units={
            "ghi": "W/m²",
            "dni": "W/m²",
            "dhi": "W/m²",
            "dry_bulb_temp": "C",
            "wind_speed_ms": "1",
        },
        notes=notes,
        declared_columns=columns,
    )
    steps = list(range(len(numeric_rows)))
    return canonical_table_bytes_v2(steps, ("step", *columns), numeric_rows, meta=meta)


__all__ = [
    "EpwLocation",
    "convert_epw_to_device_data_csv",
    "is_epw_file",
]
