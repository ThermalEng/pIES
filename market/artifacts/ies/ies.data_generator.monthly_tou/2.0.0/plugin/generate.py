"""Official `ies.data_generator.monthly_tou@2.0.0` data generator plugin (zero SDK dependency)."""

from __future__ import annotations

import calendar
import csv
import json
import os
from decimal import Decimal
from pathlib import Path

_STEPS_PER_DAY = {"15min": 96, "30min": 48, "1h": 24}

_ENERGY_DENOM_SI_JOULES: dict[str, Decimal] = {
    "j": Decimal("1"),
    "kj": Decimal("1000"),
    "mj": Decimal("1000000"),
    "gj": Decimal("1000000000"),
    "wh": Decimal("3600"),
    "kwh": Decimal("3600000"),
    "mwh": Decimal("3600000000"),
    "gwh": Decimal("3600000000000"),
    "kcal": Decimal("4186.8"),
}

_VOLUME_DENOM_SI_M3: dict[str, Decimal] = {
    "m3": Decimal("1"),
    "千m³": Decimal("1000"),
}

_MASS_DENOM_SI_KG: dict[str, Decimal] = {
    "kg": Decimal("1"),
    "t": Decimal("1000"),
}

_CURRENCY_ALIASES: dict[str, str] = {
    "cny": "CNY",
    "元": "CNY",
    "人民币": "CNY",
    "usd": "USD",
    "美元": "USD",
    "eur": "EUR",
    "欧元": "EUR",
    "jpy": "JPY",
    "日元": "JPY",
    "gbp": "GBP",
    "英镑": "GBP",
}

_DENOM_ALIASES: dict[str, str] = {
    "m³": "m3",
    "m3": "m3",
    "立方米": "m3",
    "方": "m3",
    "千m³": "千m³",
    "千立方米": "千m³",
    "nm³": "nm3",
    "公斤": "kg",
    "千克": "kg",
    "吨": "t",
}


def _resolve_input_path(work_in: Path, declared_path: str) -> Path:
    if declared_path.startswith("/work/in/"):
        return work_in / declared_path.removeprefix("/work/in/")
    p = Path(declared_path)
    return p if p.is_absolute() else work_in / p


def _split_price_unit(unit: str) -> tuple[str, str]:
    raw = unit.strip()
    if "/" not in raw:
        raise ValueError(f"Invalid price unit (expected <currency>/<denom>): {unit!r}")
    cur_raw, denom_raw = raw.split("/", 1)
    cur_key = cur_raw.strip().lower()
    cur = _CURRENCY_ALIASES.get(cur_key, cur_raw.strip())
    denom_key = denom_raw.strip().lower()
    denom = _DENOM_ALIASES.get(denom_key, denom_key)
    return cur, denom


def _unit_scale_factor(src_unit: str, dst_unit: str) -> Decimal:
    src_cur, src_denom = _split_price_unit(src_unit)
    dst_cur, dst_denom = _split_price_unit(dst_unit)
    if src_cur != dst_cur:
        raise ValueError(
            f"Currency mismatch between monthly input ({src_unit!r}) and target unit ({dst_unit!r}); "
            "cross-currency FX conversion is forbidden"
        )
    if src_denom == dst_denom:
        return Decimal("1")
    for table in (_ENERGY_DENOM_SI_JOULES, _VOLUME_DENOM_SI_M3, _MASS_DENOM_SI_KG):
        if src_denom in table and dst_denom in table:
            return table[dst_denom] / table[src_denom]
    raise ValueError(f"Incompatible price unit denominators: {src_unit!r} -> {dst_unit!r}")


def _read_price_curve(
    csv_path: Path,
    *,
    column: str | None = None,
) -> tuple[list[Decimal], str | None, str | None]:
    raw_lines = csv_path.read_text(encoding="utf-8").splitlines()
    csv_res: str | None = None
    csv_units: dict[str, str] = {}
    data_lines: list[str] = []
    for ln in raw_lines:
        stripped = ln.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            header = stripped[1:].strip()
            if header.startswith("resolution:"):
                csv_res = header.split(":", 1)[1].strip() or None
            elif header.startswith("unit.") and ":" in header:
                col_key, u_val = header[5:].split(":", 1)
                csv_units[col_key.strip()] = u_val.strip()
            continue
        data_lines.append(ln)
    reader = csv.DictReader(data_lines)
    fieldnames = [c for c in (reader.fieldnames or []) if c != "step"]
    col = column or (
        "price" if "price" in fieldnames else (fieldnames[0] if len(fieldnames) == 1 else None)
    )
    if not col or col not in fieldnames:
        raise ValueError(
            f"Monthly price CSV {csv_path} cannot resolve column {column!r} from {fieldnames!r}"
        )
    values = [Decimal(row[col].strip()) for row in reader]
    if not values:
        raise ValueError(f"Monthly price CSV {csv_path} has no rows")
    return values, csv_res, csv_units.get(col)


def _format_decimal(val: Decimal) -> str:
    s = format(val, "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return "0" if s in ("", "-0") else s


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
    if resolution not in _STEPS_PER_DAY:
        raise ValueError(f"Unsupported resolution: {resolution!r}")
    day_steps = _STEPS_PER_DAY[resolution]
    target_unit = str(expected["columns"][0]["unit"])
    start_year = int(baseline["start_year"])
    operation_years = int(baseline["operation_years"])
    horizon = int(baseline["horizon_point_count"])
    escalation = Decimal(str(params.get("annual_escalation", 0.0)))

    refs_by_param = {
        str(ref.get("param_path") or ""): ref
        for ref in (context.get("resolved_references") or [])
        if isinstance(ref, dict)
    }

    month_curves: dict[int, list[Decimal]] = {}
    for m in range(1, 13):
        key = f"month_{m}"
        ref = refs_by_param.get(key)
        if ref is None:
            raise ValueError(f"Missing resolved reference for {key}")
        raw_vals, csv_res, csv_unit = _read_price_curve(
            _resolve_input_path(work_in, str(ref["input_path"])),
            column=ref.get("column"),
        )
        ref_res = str(ref.get("resolution") or csv_res or "").strip()
        if ref_res and ref_res != resolution:
            raise ValueError(
                f"Resolution mismatch on {key}: input {ref_res!r} != target {resolution!r}"
            )
        if len(raw_vals) != day_steps:
            raise ValueError(
                f"{key} daily curve requires exactly {day_steps} steps at {resolution}, got {len(raw_vals)}"
            )
        ref_unit = str(ref.get("unit") or csv_unit or target_unit).strip()
        factor = _unit_scale_factor(ref_unit, target_unit)
        month_curves[m] = [v * factor for v in raw_vals] if factor != Decimal("1") else raw_vals

    dataset_id = str(
        context.get("output_csv_dataset_id") or expected.get("dataset_id") or "monthly_tou"
    )
    lines = [
        "# schema: ies.device-data",
        "# schema_version: 1.0.0",
        f"# dataset_id: {dataset_id}",
        "# source_mode: data_full",
        f"# resolution: {resolution}",
        f"# unit.price: {target_unit}",
        "step,price",
    ]
    step = 0
    for year_idx in range(operation_years):
        year = start_year + year_idx
        mult = (Decimal("1") + escalation) ** year_idx if escalation != Decimal("0") else Decimal("1")
        for m in range(1, 13):
            days = calendar.monthrange(year, m)[1]
            curve = (
                [v * mult for v in month_curves[m]]
                if mult != Decimal("1")
                else month_curves[m]
            )
            formatted_day = [_format_decimal(v) for v in curve]
            for _ in range(days):
                for price_str in formatted_day:
                    lines.append(f"{step},{price_str}")
                    step += 1

    if step != horizon:
        raise ValueError(f"Expanded length {step} != project horizon {horizon}")

    (work_out / "output.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
