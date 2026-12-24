"""Standalone 1.9.0 validator and market-summary projector for `ies.device-model` and `.device.zip`.

Zero `iesplan` and zero `pies_sdk` dependencies.
Validates:
- `device-model-1.0.0.schema.json` (including `device.category`/`tier`/`tags`, retired `inputs`)
- properties, interfaces, equations, `predefined_interfaces`, `economics` (`existing`/`new`,
  single currency, dimensional consistency), and bundled `data/*.csv` (`ies.device-data@1.0.0`
  and `ies.price-series@1.0.0` without `# device_id:`)
- `.device.zip` archive layout, safety bounds, SVG/media checks, and `meta.yaml` consistency
- `device_summary` projection matching `market-index-1.0.0.schema.json`
"""

from __future__ import annotations

import csv
import io
import math
import re
import stat
import zipfile
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
from typing import Any

from contracts.public_format import (
    PUBLIC_UNIT_DIMS,
    PublicFormatError,
    parse_public_unit_tokens,
)
from jsonschema import Draft202012Validator

from pies_market._common import MarketValidationError
from pies_market._contracts import (
    BUNDLED_CSV_SCHEMAS,
    MAX_DEVICE_PACKAGE_ENTRIES,
    MAX_DEVICE_ZIP_COMPRESSED_BYTES,
    MAX_DEVICE_ZIP_UNCOMPRESSED_BYTES,
    MAX_MEDIA_FILES,
    OPTIONAL_DOC_FILENAMES,
    SafeYamlError,
    check_finite_json,
    check_relative_path,
    collect_dir_data_files,
    device_tag_limits,
    load_contract_schema,
    load_safe_yaml,
    parse_artifact_id,
    public_currency_vocabulary,
    validate_doc_bytes,
    validate_media_entry,
)

DEVICE_MODEL_SCHEMA = "ies.device-model"
DEVICE_MODEL_VERSION = "1.0.0"

DEVICE_CATEGORIES: tuple[str, ...] = (
    "boundary",
    "generation",
    "conversion",
    "storage",
    "load",
    "network",
)
DEVICE_TIERS: tuple[str, ...] = ("generic", "specialized")
MAX_TAGS, MAX_TAG_LEN = device_tag_limits()

MAX_ZIP_ENTRIES = MAX_DEVICE_PACKAGE_ENTRIES
MAX_ZIP_COMPRESSED_BYTES = MAX_DEVICE_ZIP_COMPRESSED_BYTES
MAX_ZIP_UNCOMPRESSED_BYTES = MAX_DEVICE_ZIP_UNCOMPRESSED_BYTES

_LOCAL_ID_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_ID_RE = re.compile(r"^[a-z0-9]+([._-][a-z0-9]+)*$")
_STEP_INT_RE = re.compile(r"^(?:0|[1-9][0-9]*)$")
_RELATION_SPLIT_RE = re.compile(r"\s*=\s*")
_IDENT_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_NUMBER_TOKEN_RE = re.compile(r"[0-9]+(?:\.[0-9]+)?")
_TIME_INDEX_RE = re.compile(r"\[t\s*(?:([-+])\s*([0-9]+))?\]")

_DAY_POINTS: dict[str, int] = {"15min": 96, "30min": 48, "1h": 24}
_CURRENCIES, _CURRENCY_ALIASES = public_currency_vocabulary()

@lru_cache(maxsize=1)
def _device_model_validator() -> Draft202012Validator:
    return Draft202012Validator(load_contract_schema("device-model-1.0.0.schema.json"))


def _add_dims(left: Mapping[str, int], right: Mapping[str, int], sign: int = 1) -> dict[str, int]:
    out = dict(left)
    for k, v in right.items():
        nv = out.get(k, 0) + sign * v
        if nv == 0:
            out.pop(k, None)
        else:
            out[k] = nv
    return out


def parse_unit_dims(unit: str) -> dict[str, int]:
    """Parse a pure unit string via ``contracts.public_format`` and aggregate dimension exponents."""
    try:
        numerator, denominator = parse_public_unit_tokens(unit)
    except PublicFormatError as exc:
        raise MarketValidationError(str(exc)) from exc
    dims: dict[str, int] = {}
    for sign, tokens in ((1, numerator), (-1, denominator)):
        for _, uid in tokens:
            dims = _add_dims(dims, PUBLIC_UNIT_DIMS[uid.lower()], sign)
    return dims


def is_known_unit(unit: str) -> bool:
    try:
        parse_unit_dims(unit)
        return True
    except MarketValidationError:
        return False


def extract_currency(unit: str) -> str | None:
    stripped = (unit or "").strip()
    if not stripped:
        return None
    head = stripped.split("/", 1)[0].strip().lower()
    return _CURRENCY_ALIASES.get(head)


def units_compatible(u1: str, u2: str) -> bool:
    return parse_unit_dims(u1) == parse_unit_dims(u2)


def _driver_dimensions(port_unit: str, aggregation: str | None) -> dict[str, int]:
    dims = parse_unit_dims(port_unit)
    if aggregation == "integrate_positive":
        if dims == {"power": 1}:
            return {"energy": 1}
        return _add_dims(dims, {"time": 1})
    return dims


def _resolve_tariff_aggregation(port_unit: str, declared: str | None) -> str:
    if declared in ("integrate_positive", "sum_positive"):
        return declared
    dims = parse_unit_dims(port_unit)
    if dims == {"power": 1} or dims.get("time", 0) < 0:
        return "integrate_positive"
    return "sum_positive"


def _parse_money_atom(mapping: object, *, allow_negative: bool, label: str) -> tuple[Decimal, str]:
    if not isinstance(mapping, Mapping) or set(mapping) != {"value", "unit"}:
        raise MarketValidationError(f"{label} must contain exact keys {{value, unit}}")
    raw_val = mapping.get("value")
    if not isinstance(raw_val, str) or not raw_val.strip():
        raise MarketValidationError(f"{label}.value must be a non-empty decimal string")
    try:
        dec = Decimal(raw_val.strip())
    except (InvalidOperation, ValueError) as exc:
        raise MarketValidationError(f"{label}.value invalid decimal: {raw_val!r}") from exc
    if not dec.is_finite():
        raise MarketValidationError(f"{label}.value must be finite")
    if not allow_negative and dec < 0:
        raise MarketValidationError(f"{label}.value must be non-negative: {dec}")
    raw_unit = mapping.get("unit")
    if not isinstance(raw_unit, str) or not raw_unit.strip():
        raise MarketValidationError(f"{label}.unit must be a non-empty string")
    parse_unit_dims(raw_unit.strip())
    return dec, raw_unit.strip()


def _check_currency_and_dims(
    unit: str,
    *,
    currency: str | None,
    extra_dims: Mapping[str, int] | None = None,
    expected_dims: Mapping[str, int] | None = None,
    require_slash: bool = False,
    label: str,
) -> str:
    unit_currency = extract_currency(unit)
    if unit_currency is None:
        raise MarketValidationError(f"{label}: missing valid currency in unit {unit!r}")
    if currency is not None and unit_currency != currency:
        raise MarketValidationError(
            f"{label}: currency mismatch ({currency!r} vs {unit_currency!r}); single currency required"
        )
    if require_slash and "/" not in unit:
        raise MarketValidationError(f"{label}: rate unit {unit!r} must specify denominator after '/'")
    product = parse_unit_dims(unit)
    if extra_dims:
        product = _add_dims(product, extra_dims)
    target = dict(expected_dims) if expected_dims is not None else {"currency": 1}
    if product != target:
        raise MarketValidationError(
            f"{label}: unit {unit!r} dimension mismatch (got {product}, expected {target})"
        )
    return unit_currency


def _price_repeat_cycle_lengths(resolution: str) -> tuple[int, int, int]:
    day = _DAY_POINTS[resolution]
    return (day, day * 7, day * 365)


def _is_device_data_csv(raw_bytes: bytes) -> bool:
    return _read_csv_schema_marker(raw_bytes) == "ies.device-data"


def _is_price_series_csv(raw_bytes: bytes) -> bool:
    return _read_csv_schema_marker(raw_bytes) == "ies.price-series"


def _read_csv_schema_marker(raw_bytes: bytes) -> str | None:
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if not stripped.startswith("#"):
            break
        body = stripped[1:].strip()
        if ":" not in body:
            continue
        key, _, val = body.partition(":")
        if key.strip() == "schema":
            return val.strip()
    return None


def _parse_price_series_csv(raw_bytes: bytes, *, label: str) -> tuple[str, str, tuple[Decimal, ...]]:
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise MarketValidationError(f"{label}: invalid UTF-8 ({exc})") from exc

    meta: dict[str, str] = {}
    header: list[str] | None = None
    rows: list[list[str]] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            if header is not None:
                raise MarketValidationError(f"{label}: comment lines are forbidden after CSV header")
            body = stripped[1:].strip()
            if ":" not in body:
                continue
            key, _, val = body.partition(":")
            key = key.strip()
            if key == "device_id":
                raise MarketValidationError(f"{label}: retired '# device_id:' metadata is forbidden")
            if key in meta:
                raise MarketValidationError(f"{label}: duplicate metadata key {key!r}")
            meta[key] = val.strip()
            continue
        cells = [c.strip() for c in stripped.split(",")]
        if header is None:
            header = cells
        else:
            rows.append(cells)

    required = ("schema", "schema_version", "resolution", "unit")
    missing = [k for k in required if k not in meta]
    if missing:
        raise MarketValidationError(f"{label}: missing required price metadata {missing!r}")
    unknown = sorted(set(meta) - set(required))
    if unknown:
        raise MarketValidationError(f"{label}: unknown price metadata keys {unknown!r}")
    expected_price_ver = BUNDLED_CSV_SCHEMAS["ies.price-series"]
    if meta["schema"] != "ies.price-series" or meta["schema_version"] != expected_price_ver:
        raise MarketValidationError(f"{label}: expected ies.price-series@1.0.0")
    resolution = meta["resolution"]
    if resolution not in _DAY_POINTS:
        raise MarketValidationError(f"{label}: invalid resolution {resolution!r}")
    unit = meta["unit"]
    if not is_known_unit(unit) or extract_currency(unit) is None:
        raise MarketValidationError(f"{label}: invalid price unit {unit!r}")
    if header != ["step", "price"]:
        raise MarketValidationError(f"{label}: expected header ['step', 'price'], got {header!r}")
    if not rows:
        raise MarketValidationError(f"{label}: price CSV has no data rows")

    values: list[Decimal] = []
    for idx, cells in enumerate(rows):
        if len(cells) != 2 or not _STEP_INT_RE.fullmatch(cells[0]) or int(cells[0]) != idx:
            raise MarketValidationError(f"{label}: invalid step at row {idx}")
        try:
            dec = Decimal(cells[1])
        except InvalidOperation as exc:
            raise MarketValidationError(f"{label}: invalid decimal price at row {idx}: {cells[1]!r}") from exc
        if not dec.is_finite():
            raise MarketValidationError(f"{label}: non-finite price at row {idx}")
        values.append(dec)
    return resolution, unit, tuple(values)


def _parse_device_data_csv(
    raw_bytes: bytes,
    *,
    label: str,
) -> tuple[dict[str, str], dict[str, str], tuple[str, ...], list[list[float]]]:
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise MarketValidationError(f"{label}: invalid UTF-8 ({exc})") from exc
    if text.startswith("\ufeff"):
        raise MarketValidationError(f"{label}: UTF-8 BOM is forbidden in ies.device-data")
    if "\r" in text:
        raise MarketValidationError(f"{label}: CRLF line endings are forbidden; use LF")

    lines = text.split("\n")
    meta: dict[str, str] = {}
    units: dict[str, str] = {}
    header_idx: int | None = None
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            body = stripped[1:].strip()
            if ":" not in body:
                raise MarketValidationError(f"{label}: malformed metadata line {line!r}")
            key, val = body.split(":", 1)
            key = key.strip()
            val = val.strip()
            if key in meta:
                raise MarketValidationError(f"{label}: duplicate metadata key {key!r}")
            meta[key] = val
            if key == "device_id":
                raise MarketValidationError(f"{label}: retired '# device_id:' metadata is forbidden")
            if key.startswith("unit."):
                col = key[5:]
                if not col:
                    raise MarketValidationError(f"{label}: empty column name in {key!r}")
                units[col] = val
            elif key.startswith("note."):
                continue
            elif key not in {
                "schema",
                "schema_version",
                "dataset_id",
                "source_mode",
                "resolution",
                "prepared",
                "point_count",
            }:
                raise MarketValidationError(f"{label}: unknown metadata key {key!r}")
            continue
        header_idx = idx
        break

    if header_idx is None:
        raise MarketValidationError(f"{label}: missing CSV header")
    for req in ("schema", "schema_version", "dataset_id", "source_mode", "resolution"):
        if req not in meta:
            raise MarketValidationError(f"{label}: missing required metadata {req!r}")
    expected_data_ver = BUNDLED_CSV_SCHEMAS["ies.device-data"]
    if meta["schema"] != "ies.device-data" or meta["schema_version"] != expected_data_ver:
        raise MarketValidationError(f"{label}: expected ies.device-data@1.0.0")
    if not _ID_RE.fullmatch(meta["dataset_id"]):
        raise MarketValidationError(f"{label}: invalid dataset_id {meta['dataset_id']!r}")
    if meta["source_mode"] not in ("data_repeat", "data_full", "data_raw"):
        raise MarketValidationError(f"{label}: invalid source_mode {meta['source_mode']!r}")
    if meta["resolution"] not in _DAY_POINTS:
        raise MarketValidationError(f"{label}: invalid resolution {meta['resolution']!r}")

    header = tuple(c.strip().lower() for c in next(csv.reader([lines[header_idx]])))
    if not header or header[0] != "step":
        raise MarketValidationError(f"{label}: first CSV column must be 'step', got {header!r}")
    if len(set(header)) != len(header):
        raise MarketValidationError(f"{label}: duplicate column names in header {header!r}")
    data_cols = header[1:]
    if not data_cols:
        raise MarketValidationError(f"{label}: at least one data column is required")
    for col in data_cols:
        if not _LOCAL_ID_RE.fullmatch(col):
            raise MarketValidationError(f"{label}: invalid data column name {col!r}")
        if col not in units:
            raise MarketValidationError(f"{label}: missing '# unit.{col}:' metadata")
        if not is_known_unit(units[col]):
            raise MarketValidationError(f"{label}: unknown unit for column {col!r}: {units[col]!r}")
    extra_units = sorted(set(units) - set(data_cols))
    if extra_units:
        raise MarketValidationError(f"{label}: unit declarations for unknown columns {extra_units!r}")

    parsed_rows: list[list[float]] = []
    reader = csv.reader(io.StringIO("\n".join(lines[header_idx + 1 :])))
    for row_idx, row in enumerate(reader):
        if not row or all(not c.strip() for c in row):
            continue
        if row[0].lstrip().startswith("#"):
            raise MarketValidationError(f"{label}: comments are forbidden in CSV data rows")
        if len(row) != len(header):
            raise MarketValidationError(f"{label}: row width mismatch at data row {row_idx}")
        if not _STEP_INT_RE.fullmatch(row[0].strip()) or int(row[0].strip()) != len(parsed_rows):
            raise MarketValidationError(
                f"{label}: non-sequential step at data row {len(parsed_rows)}: {row[0]!r}"
            )
        nums: list[float] = []
        for col, cell in zip(data_cols, row[1:], strict=True):
            try:
                num = float(cell.strip())
            except ValueError as exc:
                raise MarketValidationError(f"{label}: invalid numeric value in {col!r}: {cell!r}") from exc
            if not math.isfinite(num):
                raise MarketValidationError(f"{label}: non-finite number in {col!r}: {cell!r}")
            nums.append(num)
        parsed_rows.append(nums)

    if not parsed_rows:
        raise MarketValidationError(f"{label}: CSV must contain at least one data row")

    if meta.get("prepared") == "true":
        pc_raw = meta.get("point_count")
        if not pc_raw or not pc_raw.isdigit() or int(pc_raw) != len(parsed_rows):
            raise MarketValidationError(f"{label}: prepared=true point_count mismatch")
    elif meta["source_mode"] == "data_repeat":
        day = _DAY_POINTS[meta["resolution"]]
        allowed = (day, day * 7, day * 365, day * 366)
        if len(parsed_rows) not in allowed:
            raise MarketValidationError(
                f"{label}: data_repeat row count {len(parsed_rows)} must be one of {allowed}"
            )
    return meta, units, data_cols, parsed_rows


def _resolve_numeric_range(
    vr: Mapping[str, Any] | None,
    props: Mapping[str, Any],
) -> tuple[float | None, float | None]:
    if not isinstance(vr, Mapping):
        return None, None
    bounds: list[float | None] = []
    for side in ("minimum", "maximum"):
        raw = vr.get(side)
        if raw is None:
            bounds.append(None)
        elif isinstance(raw, Mapping):
            ref = raw.get("property_ref")
            pval = (props.get(ref) or {}).get("value") if isinstance(ref, str) else None
            bounds.append(
                float(pval)
                if isinstance(pval, (int, float)) and not isinstance(pval, bool)
                else None
            )
        else:
            bounds.append(float(raw))
    return bounds[0], bounds[1]


def _split_relation(expression: str, relation_id: str) -> tuple[str, str]:
    """Split `lhs = rhs`, rejecting missing/multiple '=' or empty sides (parity with pIES backend)."""
    parts = _RELATION_SPLIT_RE.split(expression, maxsplit=1)
    if len(parts) != 2:
        raise MarketValidationError(
            f"equations.relations.{relation_id} must be in 'lhs = rhs' form"
        )
    lhs, rhs = (p.strip() for p in parts)
    if not lhs or not rhs:
        raise MarketValidationError(
            f"equations.relations.{relation_id} cannot have an empty side around '='"
        )
    if _RELATION_SPLIT_RE.search(rhs):
        raise MarketValidationError(
            f"equations.relations.{relation_id} must contain only a single '='"
        )
    return lhs, rhs


def _reference_atoms(side: str, relation_id: str) -> tuple[tuple[str, ...], tuple[int, ...]]:
    """Extract identifier atoms and [t]/[t-1] offsets with strict whitelist grammar."""
    atoms: list[str] = []
    offsets: list[int] = []
    pos = 0
    while pos < len(side):
        ch = side[pos]
        if ch.isspace():
            pos += 1
            continue
        if ch.isdigit():
            nm = _NUMBER_TOKEN_RE.match(side, pos)
            assert nm is not None
            end = nm.end()
            if end < len(side) and (side[end].isalnum() or side[end] in "_."):
                raise MarketValidationError(
                    f"equations.relations.{relation_id} numeric literal {nm.group(0)!r} "
                    f"followed by illegal character {side[end]!r}"
                )
            pos = end
            continue
        if ch in "+-*/^%(),<>=":
            pos += 1
            continue
        m = _IDENT_TOKEN_RE.match(side, pos)
        if not m:
            raise MarketValidationError(
                f"equations.relations.{relation_id} contains illegal character {ch!r}"
            )
        name = m.group(0)
        pos = m.end()
        if pos < len(side) and side[pos] == "(":
            raise MarketValidationError(
                f"equations.relations.{relation_id} forbids function call {name}(...)"
            )
        if pos < len(side) and side[pos] == "[":
            tm = _TIME_INDEX_RE.match(side, pos)
            if not tm:
                raise MarketValidationError(
                    f"equations.relations.{relation_id} invalid time index on {name!r} "
                    "(only [t] and [t-1] allowed)"
                )
            offset = 0
            if tm.group(1) is not None:
                offset = int(tm.group(2))
                if tm.group(1) == "-":
                    offset = -offset
                if offset > 0:
                    raise MarketValidationError(
                        f"equations.relations.{relation_id} forbids future reference "
                        f"{name}[t+{offset}] (only [t] and [t-1] allowed)"
                    )
                if offset < -1:
                    raise MarketValidationError(
                        f"equations.relations.{relation_id} forbids deep past reference "
                        f"{name}[t{offset}] (only [t] and [t-1] allowed)"
                    )
            offsets.append(offset)
            pos = tm.end()
        else:
            offsets.append(0)
        atoms.append(name)
    return tuple(atoms), tuple(offsets)


def _check_equation_cycles(
    variable_ids: Mapping[str, Any],
    edges: list[tuple[str, tuple[str, ...]]],
) -> None:
    """Detect circular dependencies among equation variables (ignoring self-loop state transitions)."""
    graph: dict[str, set[str]] = {vid: set() for vid in variable_ids}
    for out_var, refs in edges:
        if out_var in graph:
            graph[out_var].update(r for r in refs if r in graph and r != out_var)
    white, gray, black = 0, 1, 2
    color: dict[str, int] = {vid: white for vid in graph}
    stack: list[str] = []

    def visit(vid: str) -> None:
        color[vid] = gray
        stack.append(vid)
        for nxt in sorted(graph[vid]):
            if color[nxt] == gray:
                idx = stack.index(nxt)
                cycle = stack[idx:] + [nxt]
                raise MarketValidationError(
                    f"equations contain circular dependency: {' -> '.join(cycle)}"
                )
            if color[nxt] == white:
                visit(nxt)
        stack.pop()
        color[vid] = black

    for vid in graph:
        if color[vid] == white:
            visit(vid)


def _validate_structure_and_equations(doc: Mapping[str, Any]) -> None:
    device = doc["device"]
    if device.get("category") not in DEVICE_CATEGORIES:
        raise MarketValidationError(f"device.category must be one of {DEVICE_CATEGORIES}")
    tier = device.get("tier", "generic")
    if tier not in DEVICE_TIERS:
        raise MarketValidationError(f"device.tier must be one of {DEVICE_TIERS}")
    raw_tags = device.get("tags")
    if raw_tags is not None:
        if len(raw_tags) > MAX_TAGS:
            raise MarketValidationError(f"device.tags exceeds {MAX_TAGS} items")
        seen_tags: set[str] = set()
        for idx, tag in enumerate(raw_tags):
            cleaned = tag.strip() if isinstance(tag, str) else ""
            if not cleaned or len(cleaned) > MAX_TAG_LEN:
                raise MarketValidationError(
                    f"device.tags[{idx}] must be 1..{MAX_TAG_LEN} non-whitespace chars"
                )
            if cleaned in seen_tags:
                raise MarketValidationError(f"device.tags contains duplicate tag {cleaned!r}")
            seen_tags.add(cleaned)

    props = doc.get("properties") or {}
    for pid, prop in props.items():
        if not _ID_RE.fullmatch(pid):
            raise MarketValidationError(f"Invalid property id: {pid!r}")
        if not is_known_unit(str(prop["unit"])):
            raise MarketValidationError(f"properties.{pid}.unit unknown: {prop['unit']!r}")
        vr = prop.get("valid_range")
        if isinstance(vr, Mapping):
            lo, hi = vr.get("minimum"), vr.get("maximum")
            if lo is not None and hi is not None and float(lo) > float(hi):
                raise MarketValidationError(f"properties.{pid}.valid_range minimum > maximum")

    ifaces = doc.get("interfaces") or {}
    for iid, iface in ifaces.items():
        if not _ID_RE.fullmatch(iid):
            raise MarketValidationError(f"Invalid interface id: {iid!r}")
        if not is_known_unit(str(iface["unit"])):
            raise MarketValidationError(f"interfaces.{iid}.unit unknown: {iface['unit']!r}")
        vr = iface.get("valid_range") or {}
        for side in ("minimum", "maximum"):
            b = vr.get(side)
            if isinstance(b, Mapping):
                ref = b.get("property_ref")
                if ref not in props:
                    raise MarketValidationError(
                        f"interfaces.{iid}.valid_range.{side} unknown property_ref {ref!r}"
                    )
        lo, hi = _resolve_numeric_range(vr, props)
        if not isinstance(vr.get("minimum"), Mapping) and not isinstance(vr.get("maximum"), Mapping):
            if lo is not None and hi is not None and lo > hi:
                raise MarketValidationError(f"interfaces.{iid}.valid_range minimum > maximum")

    eq = doc.get("equations") or {}
    variables = eq.get("variables") or {}
    allowed_syms = set(props) | set(ifaces) | {"step_duration"}
    for vid, vspec in variables.items():
        if not _ID_RE.fullmatch(vid):
            raise MarketValidationError(f"Invalid equation variable id: {vid!r}")
        if not is_known_unit(str(vspec["unit"])):
            raise MarketValidationError(f"equations.variables.{vid}.unit unknown: {vspec['unit']!r}")
        vr = vspec.get("valid_range")
        if isinstance(vr, Mapping):
            for side in ("minimum", "maximum"):
                b = vr.get(side)
                if isinstance(b, Mapping) and b.get("property_ref") not in props:
                    ref_name = b.get("property_ref")
                    raise MarketValidationError(
                        f"equations.variables.{vid}.valid_range.{side} unknown property_ref {ref_name!r}"
                    )
            lo_raw = vr.get("minimum")
            hi_raw = vr.get("maximum")
            if (
                isinstance(lo_raw, (int, float))
                and not isinstance(lo_raw, bool)
                and isinstance(hi_raw, (int, float))
                and not isinstance(hi_raw, bool)
                and float(lo_raw) > float(hi_raw)
            ):
                raise MarketValidationError(
                    f"equations.variables.{vid}.valid_range.minimum ({lo_raw}) > maximum ({hi_raw})"
                )
        init = vspec.get("initial")
        if isinstance(init, Mapping):
            if "property_ref" in init and init["property_ref"] not in props:
                raise MarketValidationError(
                    f"equations.variables.{vid}.initial unknown property_ref {init['property_ref']!r}"
                )
            if "expression" in init:
                expr = str(init["expression"])
                if not expr.strip():
                    raise MarketValidationError(
                        f"equations.variables.{vid}.initial.expression must be non-empty"
                    )
                names, _ = _reference_atoms(expr, f"{vid}.initial")
                if "[" in expr or "]" in expr:
                    raise MarketValidationError(
                        f"equations.variables.{vid}.initial expression cannot index time"
                    )
                for name in names:
                    if name not in props:
                        raise MarketValidationError(
                            f"equations.variables.{vid}.initial references non-property {name!r}"
                        )
        allowed_syms.add(vid)

    seen_rel: set[str] = set()
    relation_edges: list[tuple[str, tuple[str, ...]]] = []
    for rel in eq.get("relations") or []:
        rid = rel["id"]
        if not isinstance(rid, str) or not _ID_RE.fullmatch(rid):
            raise MarketValidationError(f"Invalid equation relation id: {rid!r}")
        if rid in seen_rel:
            raise MarketValidationError(f"Duplicate equation relation id: {rid!r}")
        seen_rel.add(rid)
        expr = str(rel["expression"])
        lhs, rhs = _split_relation(expr, rid)
        lhs_atoms, _ = _reference_atoms(lhs, rid)
        rhs_atoms, _ = _reference_atoms(rhs, rid)
        for name in lhs_atoms + rhs_atoms:
            if name not in allowed_syms:
                raise MarketValidationError(
                    f"equations.relations.{rid} references undeclared symbol {name!r}"
                )
        if len(lhs_atoms) not in (1, 2):
            raise MarketValidationError(
                f"equations.relations.{rid} LHS must reference 1 or 2 variables (got {len(lhs_atoms)})"
            )
        relation_edges.append((lhs_atoms[0], rhs_atoms))

    _check_equation_cycles(variables, relation_edges)


def _validate_predefined_and_bundled(
    doc: Mapping[str, Any],
    *,
    bundled_files: Mapping[str, bytes] | None,
) -> None:
    ifaces = doc.get("interfaces") or {}
    props = doc.get("properties") or {}
    predef = doc.get("predefined_interfaces") or {}
    for iid, binding in predef.items():
        fld = f"predefined_interfaces.{iid}"
        spec = ifaces.get(iid)
        if spec is None or spec.get("type", "blind") != "predefined":
            raise MarketValidationError(f"{fld}: interface {iid!r} is missing or not type 'predefined'")
        if "ref" in binding or binding.get("mode") == "data_full":
            raise MarketValidationError(
                f"{fld}: database 'ref' and 'data_full' are forbidden in device prototypes"
            )
        mode = binding.get("mode")
        if mode == "constant":
            val = float(binding["value"])
            lo, hi = _resolve_numeric_range(spec.get("valid_range"), props)
            if (lo is not None and val < lo) or (hi is not None and val > hi):
                raise MarketValidationError(f"{fld}.value={val} out of valid_range [{lo}, {hi}]")
        elif mode == "data_repeat":
            path_val = str(binding["path"])
            if bundled_files is None:
                raise MarketValidationError(
                    f"{fld}.path={path_val!r} is forbidden in standalone .device.yaml; package as .device.zip"
                )
            raw_csv = bundled_files.get(path_val)
            if raw_csv is None:
                raise MarketValidationError(f"{fld}.path={path_val!r} missing from device package data/")
            meta, units, data_cols, rows = _parse_device_data_csv(raw_csv, label=path_val)
            if meta["source_mode"] != mode:
                raise MarketValidationError(
                    f"{fld}: CSV source_mode {meta['source_mode']!r} != binding mode {mode!r}"
                )
            explicit_col = binding.get("column")
            if explicit_col is not None:
                if explicit_col not in data_cols:
                    raise MarketValidationError(f"{fld}.column={explicit_col!r} not found in {path_val}")
                col_name = str(explicit_col)
            elif len(data_cols) == 1:
                col_name = data_cols[0]
            elif iid in data_cols:
                col_name = iid
            else:
                raise MarketValidationError(
                    f"{fld}: multi-column CSV {path_val} requires explicit 'column' or column named {iid!r}"
                )
            src_unit = units[col_name]
            dst_unit = str(spec["unit"])
            if not units_compatible(src_unit, dst_unit):
                raise MarketValidationError(
                    f"{fld}: column {col_name!r} unit {src_unit!r} incompatible "
                    f"with interface unit {dst_unit!r}"
                )

    # Validate ALL bundled CSVs (including unreferenced candidate seed CSVs)
    for rel_path, raw_bytes in sorted((bundled_files or {}).items()):
        if not rel_path.startswith("data/") or not rel_path.endswith(".csv"):
            raise MarketValidationError(f"Invalid bundled data path: {rel_path!r}")
        if _is_device_data_csv(raw_bytes):
            _parse_device_data_csv(raw_bytes, label=rel_path)
        elif _is_price_series_csv(raw_bytes):
            res, _unit, vals = _parse_price_series_csv(raw_bytes, label=rel_path)
            allowed = _price_repeat_cycle_lengths(res)
            if len(vals) not in allowed:
                raise MarketValidationError(
                    f"{rel_path}: seed price series length {len(vals)} not in repeat cycle {allowed}"
                )
        else:
            raise MarketValidationError(
                f"{rel_path}: unrecognized CSV schema (expected ies.device-data or ies.price-series)"
            )


def _validate_economics(
    doc: Mapping[str, Any],
    *,
    bundled_files: Mapping[str, bytes] | None,
    econ_override: Mapping[str, Any] | None = None,
) -> None:
    econ = econ_override if econ_override is not None else (doc.get("economics") or {})
    if not econ:
        return
    asset_origin = doc.get("asset_origin")
    if asset_origin not in ("existing", "new"):
        raise MarketValidationError("economics requires explicit asset_origin ('existing' or 'new')")

    props = doc.get("properties") or {}
    ifaces = doc.get("interfaces") or {}
    currency: str | None = None

    def _nonneg_port(iid: str, spec: Mapping[str, Any], label: str) -> None:
        if spec.get("type", "blind") not in ("in", "out"):
            raise MarketValidationError(f"{label}: port {iid!r} must be unidirectional in/out")
        lo, _ = _resolve_numeric_range(spec.get("valid_range"), props)
        if lo is None or lo < 0:
            raise MarketValidationError(f"{label}: port {iid!r} must have non-negative lower bound")

    def _validate_price_csv(
        path_val: str,
        *,
        label: str,
        port_unit: str,
        aggregation: str,
        monthly_daily: bool,
    ) -> str:
        nonlocal currency
        if bundled_files is None:
            raise MarketValidationError(
                f"{label}.path={path_val!r} forbidden in standalone .device.yaml; package as .device.zip"
            )
        raw_bytes = bundled_files.get(path_val)
        if raw_bytes is None:
            raise MarketValidationError(f"{label}.path={path_val!r} missing from device package data/")
        res, unit, vals = _parse_price_series_csv(raw_bytes, label=path_val)
        if monthly_daily:
            expected_day = _DAY_POINTS[res]
            if len(vals) != expected_day:
                raise MarketValidationError(
                    f"{label}: monthly_daily expects {expected_day} rows for {res}, got {len(vals)}"
                )
        else:
            allowed = _price_repeat_cycle_lengths(res)
            if len(vals) not in allowed:
                raise MarketValidationError(
                    f"{label}: data_repeat price length {len(vals)} not in {allowed}"
                )
        return _check_currency_and_dims(
            unit,
            currency=currency,
            extra_dims=_driver_dimensions(port_unit, aggregation),
            label=label,
        )

    if asset_origin == "existing":
        if "construction" in econ or "maintenance" in econ:
            raise MarketValidationError("existing asset_origin forbids construction/maintenance economics")
        tariffs = econ.get("energy_tariffs") or {}
        for iid, entry in sorted(tariffs.items()):
            tlabel = f"economics.energy_tariffs.{iid}"
            spec = ifaces.get(iid)
            if spec is None:
                raise MarketValidationError(f"{tlabel}: unknown interface {iid!r}")
            _nonneg_port(iid, spec, tlabel)
            agg = _resolve_tariff_aggregation(str(spec["unit"]), entry.get("aggregation"))
            expected_qty = _driver_dimensions(str(spec["unit"]), agg)
            pricing = entry["pricing"]
            pkind = pricing["kind"]
            if pkind == "constant":
                _, p_unit = _parse_money_atom(
                    pricing["value"], allow_negative=True, label=f"{tlabel}.pricing.value"
                )
                currency = _check_currency_and_dims(
                    p_unit, currency=currency, extra_dims=expected_qty, label=f"{tlabel}.pricing.value"
                )
            elif pkind == "time_series":
                if "ref" in pricing or pricing.get("mode") != "data_repeat":
                    raise MarketValidationError(
                        f"{tlabel}.pricing: prototype only allows mode='data_repeat' with path"
                    )
                currency = _validate_price_csv(
                    str(pricing["path"]),
                    label=f"{tlabel}.pricing",
                    port_unit=str(spec["unit"]),
                    aggregation=agg,
                    monthly_daily=False,
                )
            elif pkind == "monthly_daily":
                for mk in [str(i) for i in range(1, 13)]:
                    msrc = (pricing.get("months") or {}).get(mk) or {}
                    if "ref" in msrc or "path" not in msrc:
                        raise MarketValidationError(
                            f"{tlabel}.pricing.months.{mk}: prototype only allows path"
                        )
                    currency = _validate_price_csv(
                        str(msrc["path"]),
                        label=f"{tlabel}.pricing.months.{mk}",
                        port_unit=str(spec["unit"]),
                        aggregation=agg,
                        monthly_daily=True,
                    )
            elif pkind == "monthly_tiered":
                tiers = pricing.get("tiers") or []
                prev_up: Decimal | None = None
                prev_up_unit: str | None = None
                for idx, tier in enumerate(tiers):
                    tr_label = f"{tlabel}.pricing.tiers[{idx}]"
                    is_last = idx == len(tiers) - 1
                    up_raw = tier.get("up_to")
                    if is_last and up_raw is not None:
                        raise MarketValidationError(f"{tr_label}.up_to: final tier must be null")
                    if not is_last:
                        if up_raw is None:
                            raise MarketValidationError(
                                f"{tr_label}.up_to: non-final tier must set upper bound"
                            )
                        up_val, up_unit = _parse_money_atom(
                            up_raw, allow_negative=False, label=f"{tr_label}.up_to"
                        )
                        if up_val <= 0:
                            raise MarketValidationError(f"{tr_label}.up_to must be positive")
                        if parse_unit_dims(up_unit) != expected_qty:
                            raise MarketValidationError(f"{tr_label}.up_to dimensions mismatch port quantity")
                        if prev_up_unit is not None and up_unit != prev_up_unit:
                            raise MarketValidationError(f"{tr_label}.up_to unit must match previous tiers")
                        if prev_up is not None and up_val <= prev_up:
                            raise MarketValidationError(f"{tr_label}.up_to must be strictly increasing")
                        prev_up, prev_up_unit = up_val, up_unit
                    _, pr_unit = _parse_money_atom(
                        tier["price"], allow_negative=True, label=f"{tr_label}.price"
                    )
                    currency = _check_currency_and_dims(
                        pr_unit, currency=currency, extra_dims=expected_qty, label=f"{tr_label}.price"
                    )
            mcc = entry.get("max_capacity_charge")
            if mcc is not None:
                if parse_unit_dims(str(spec["unit"])) != {"power": 1}:
                    raise MarketValidationError(f"{tlabel}.max_capacity_charge only valid on power ports")
                _, rate_unit = _parse_money_atom(
                    mcc["rate"], allow_negative=False, label=f"{tlabel}.max_capacity_charge.rate"
                )
                currency = _check_currency_and_dims(
                    rate_unit,
                    currency=currency,
                    extra_dims={"power": 1},
                    require_slash=True,
                    label=f"{tlabel}.max_capacity_charge.rate",
                )
        return

    # asset_origin == "new"
    if "energy_tariffs" in econ:
        raise MarketValidationError("new asset_origin forbids energy_tariffs")
    seen_cids: set[str] = set()
    for idx, item in enumerate(econ.get("construction") or []):
        clabel = f"economics.construction[{idx}]"
        cid = item["id"]
        if cid in seen_cids:
            raise MarketValidationError(f"{clabel}.id duplicate: {cid!r}")
        seen_cids.add(cid)
        has_nonzero_fixed = False
        if item.get("fixed") is not None:
            fval, funit = _parse_money_atom(item["fixed"], allow_negative=False, label=f"{clabel}.fixed")
            currency = _check_currency_and_dims(funit, currency=currency, label=f"{clabel}.fixed")
            if fval > 0:
                has_nonzero_fixed = True
        linear_list = item.get("linear") or []
        if not has_nonzero_fixed and not linear_list:
            raise MarketValidationError(f"{clabel}: fixed and linear cannot both be empty/zero")
        for lidx, fac in enumerate(linear_list):
            llabel = f"{clabel}.linear[{lidx}]"
            pname = fac["property"]
            pspec = props.get(pname)
            if pspec is None:
                raise MarketValidationError(f"{llabel}.property unknown: {pname!r}")
            _, uc_unit = _parse_money_atom(
                fac["unit_cost"], allow_negative=False, label=f"{llabel}.unit_cost"
            )
            currency = _check_currency_and_dims(
                uc_unit,
                currency=currency,
                extra_dims=parse_unit_dims(str(pspec["unit"])),
                label=f"{llabel}.unit_cost",
            )

    seen_mids: set[str] = set()
    for idx, item in enumerate(econ.get("maintenance") or []):
        mlabel = f"economics.maintenance[{idx}]"
        mid = item["id"]
        if mid in seen_mids:
            raise MarketValidationError(f"{mlabel}.id duplicate: {mid!r}")
        seen_mids.add(mid)
        kind = item["kind"]
        if kind == "annual_constant":
            prop_dims: dict[str, int] = {}
            if item.get("property") is not None:
                pspec = props.get(item["property"])
                if pspec is None:
                    raise MarketValidationError(f"{mlabel}.property unknown: {item['property']!r}")
                prop_dims = parse_unit_dims(str(pspec["unit"]))
            _, uc_unit = _parse_money_atom(
                item["unit_cost"], allow_negative=False, label=f"{mlabel}.unit_cost"
            )
            cur = currency or extract_currency(uc_unit)
            if cur is None:
                raise MarketValidationError(f"{mlabel}.unit_cost missing currency: {uc_unit!r}")
            currency = _check_currency_and_dims(
                uc_unit,
                currency=currency,
                extra_dims=prop_dims,
                expected_dims={"currency": 1, "time": -1},
                require_slash=True,
                label=f"{mlabel}.unit_cost",
            )
        elif kind == "annual_series":
            prop_dims = {}
            if item.get("property") is not None:
                pspec = props.get(item["property"])
                if pspec is None:
                    raise MarketValidationError(f"{mlabel}.property unknown: {item['property']!r}")
                prop_dims = parse_unit_dims(str(pspec["unit"]))
            for yr, raw_amt in sorted((item.get("schedule") or {}).items()):
                _, amt_unit = _parse_money_atom(
                    raw_amt, allow_negative=False, label=f"{mlabel}.schedule.{yr}"
                )
                currency = _check_currency_and_dims(
                    amt_unit,
                    currency=currency,
                    extra_dims=prop_dims,
                    label=f"{mlabel}.schedule.{yr}",
                )
        elif kind == "interface_flow":
            iid = item["interface"]
            spec = ifaces.get(iid)
            if spec is None:
                raise MarketValidationError(f"{mlabel}.interface unknown: {iid!r}")
            _nonneg_port(iid, spec, mlabel)
            _, uc_unit = _parse_money_atom(
                item["unit_cost"], allow_negative=False, label=f"{mlabel}.unit_cost"
            )
            currency = _check_currency_and_dims(
                uc_unit,
                currency=currency,
                extra_dims=_driver_dimensions(str(spec["unit"]), item.get("aggregation")),
                label=f"{mlabel}.unit_cost",
            )


def validate_device_model_mapping(
    data: Any,
    *,
    allow_user_namespace: bool = False,
    bundled_files: Mapping[str, bytes] | None = None,
) -> dict[str, Any]:
    """Validate structural JSON Schema and 1.9.0 engineering/economic rules of a device model."""
    if not isinstance(data, Mapping):
        raise MarketValidationError("Device model must be a YAML mapping")
    doc = dict(data)
    check_finite_json(doc, "device_model")

    if "inputs" in doc:
        raise MarketValidationError("Template 'inputs' are not allowed in published market device models")

    errors = sorted(_device_model_validator().iter_errors(doc), key=lambda exc: list(exc.absolute_path))
    if errors:
        first = errors[0]
        loc = "/".join(str(p) for p in first.absolute_path) or "<root>"
        raise MarketValidationError(f"Device model invalid [{loc}]: {first.message}")

    parse_artifact_id(
        doc["device"]["id"],
        kind="device_model",
        allow_user_namespace=allow_user_namespace,
    )
    _validate_structure_and_equations(doc)
    _validate_predefined_and_bundled(doc, bundled_files=bundled_files)
    _validate_economics(doc, bundled_files=bundled_files)
    reg_econ = doc.get("regional_economics") or {}
    if isinstance(reg_econ, Mapping):
        for r_code, r_block in reg_econ.items():
            if not re.fullmatch(r"^[A-Z]{2}(?:-[A-Za-z0-9]+)?$", str(r_code)) or str(r_code) == "CUSTOM":
                raise MarketValidationError(f"Invalid regional_economics key: {r_code!r}")
            if isinstance(r_block, Mapping):
                _validate_economics(doc, bundled_files=bundled_files, econ_override=r_block)
    return doc


def validate_device_model_file(
    path: str | Path,
    *,
    allow_user_namespace: bool = False,
    bundled_files: Mapping[str, bytes] | None = None,
) -> dict[str, Any]:
    """Read and validate a `*.device.yaml` file (loading sibling `data/*.csv` when present)."""
    target = Path(path)
    if not target.is_file():
        raise MarketValidationError(f"Device model file does not exist: {target}")
    try:
        raw = load_safe_yaml(target.read_text(encoding="utf-8"))
    except SafeYamlError as exc:
        raise MarketValidationError(f"Invalid YAML in {target.name}: {exc}") from exc

    resolved_bundled = bundled_files
    if resolved_bundled is None and (target.parent / "data").is_dir():
        resolved_bundled = collect_dir_data_files(target.parent)
    return validate_device_model_mapping(
        raw,
        allow_user_namespace=allow_user_namespace,
        bundled_files=resolved_bundled,
    )


def validate_device_zip(
    zip_source: str | Path | bytes,
    *,
    allow_user_namespace: bool = False,
    require_meta: bool = True,
) -> tuple[dict[str, Any], dict[str, bytes], dict[str, Any] | None, dict[str, bytes]]:
    """Safely unpack and validate a `.device.zip` archive.

    Returns ``(device_doc, bundled_data, meta_raw, all_entries)``.
    """
    try:
        if isinstance(zip_source, (bytes, bytearray)):
            compressed_size = len(zip_source)
            raw_stream = io.BytesIO(zip_source)
        else:
            zip_p = Path(zip_source)
            compressed_size = zip_p.stat().st_size
            raw_stream = zip_p.open("rb")
    except OSError as exc:
        raise MarketValidationError(f"Cannot read device ZIP archive: {exc}") from exc
    if compressed_size > MAX_ZIP_COMPRESSED_BYTES:
        raw_stream.close()
        raise MarketValidationError(
            f"Device ZIP compressed size exceeds limit ({compressed_size} > {MAX_ZIP_COMPRESSED_BYTES} bytes)"
        )

    entries: dict[str, bytes] = {}
    with raw_stream:
        try:
            with zipfile.ZipFile(raw_stream, "r") as zf:
                infos = [info for info in zf.infolist() if not info.is_dir()]
                if len(infos) > MAX_ZIP_ENTRIES:
                    raise MarketValidationError(f"Device ZIP exceeds max entries ({MAX_ZIP_ENTRIES})")
                total_size = 0
                for info in infos:
                    mode = (info.external_attr >> 16) & 0o170000
                    if mode == stat.S_IFLNK:
                        raise MarketValidationError(f"Symlink forbidden in device ZIP: {info.filename!r}")
                    norm = check_relative_path(info.filename, "device_zip_entry")
                    if norm in entries:
                        raise MarketValidationError(f"Duplicate entry in device ZIP: {norm!r}")
                    if info.file_size < 0:
                        raise MarketValidationError(f"Negative ZIP entry size: {norm!r}")
                    total_size += info.file_size
                    if total_size > MAX_ZIP_UNCOMPRESSED_BYTES:
                        raise MarketValidationError("Device ZIP exceeds max uncompressed size")
                    entries[norm] = zf.read(info.filename)
        except zipfile.BadZipFile as exc:
            raise MarketValidationError(f"Invalid device ZIP archive: {exc}") from exc

    device_yamls = [name for name in entries if "/" not in name and name.endswith(".device.yaml")]
    if len(device_yamls) != 1:
        raise MarketValidationError(
            f"Device ZIP root must contain exactly 1 <id>.device.yaml (got {device_yamls!r})"
        )
    yaml_filename = device_yamls[0]

    bundled_data: dict[str, bytes] = {}
    meta_raw: dict[str, Any] | None = None
    media_count = 0
    allowed_docs = set(OPTIONAL_DOC_FILENAMES.values())

    for rel_path, content in sorted(entries.items()):
        if rel_path == yaml_filename:
            continue
        if rel_path == "meta.yaml":
            try:
                loaded_meta = load_safe_yaml(content.decode("utf-8"))
            except (UnicodeDecodeError, SafeYamlError) as exc:
                raise MarketValidationError(f"Invalid meta.yaml in device ZIP: {exc}") from exc
            if not isinstance(loaded_meta, Mapping):
                raise MarketValidationError("meta.yaml in device ZIP must be a mapping")
            meta_raw = dict(loaded_meta)
            check_finite_json(meta_raw, "meta.yaml")
        elif rel_path in allowed_docs:
            validate_doc_bytes(content, label=rel_path)
        elif rel_path.startswith("data/") and rel_path.endswith(".csv"):
            bundled_data[rel_path] = content
        elif rel_path.startswith("assets/"):
            media_count += 1
            if media_count > MAX_MEDIA_FILES:
                raise MarketValidationError(f"Too many media files under assets/: > {MAX_MEDIA_FILES}")
            validate_media_entry(rel_path, content)
        else:
            raise MarketValidationError(f"Unauthorized entry in device ZIP: {rel_path!r}")

    if require_meta and meta_raw is None:
        raise MarketValidationError("Device ZIP missing required meta.yaml")

    try:
        raw_device = load_safe_yaml(entries[yaml_filename].decode("utf-8"))
    except (UnicodeDecodeError, SafeYamlError) as exc:
        raise MarketValidationError(f"Invalid {yaml_filename} in device ZIP: {exc}") from exc

    device_doc = validate_device_model_mapping(
        raw_device,
        allow_user_namespace=allow_user_namespace,
        bundled_files=bundled_data,
    )
    device_id = str(device_doc["device"]["id"])
    expected_yaml = f"{device_id}.device.yaml"
    if yaml_filename != expected_yaml:
        raise MarketValidationError(
            f"Device YAML filename {yaml_filename!r} does not match device.id {device_id!r}"
        )

    if meta_raw is not None:
        if meta_raw.get("id") != device_id:
            raise MarketValidationError(
                f"meta.yaml id {meta_raw.get('id')!r} mismatches device.id {device_id!r}"
            )
        if meta_raw.get("kind") != "device_model":
            raise MarketValidationError(
                f"meta.yaml kind must be 'device_model', got {meta_raw.get('kind')!r}"
            )
        rev = meta_raw.get("revision")
        if isinstance(rev, bool) or not isinstance(rev, int) or rev < 1:
            raise MarketValidationError(f"meta.yaml revision must be integer >= 1, got {rev!r}")

    return device_doc, bundled_data, meta_raw, entries


def _summary_label(semantics: Mapping[str, Any] | None) -> dict[str, str] | None:
    if not isinstance(semantics, Mapping):
        return None
    raw = semantics.get("label")
    if not isinstance(raw, Mapping):
        return None
    out: dict[str, str] = {}
    if isinstance(raw.get("zh-CN"), str) and raw["zh-CN"].strip():
        out["zh_cn"] = raw["zh-CN"].strip()
    if isinstance(raw.get("en-US"), str) and raw["en-US"].strip():
        out["en_us"] = raw["en-US"].strip()
    return out or None


def _econ_referenced_price_paths(econ: Mapping[str, Any]) -> list[str]:
    paths: list[str] = []
    seen: set[str] = set()
    for entry in (econ.get("energy_tariffs") or {}).values():
        if not isinstance(entry, Mapping):
            continue
        pricing = entry.get("pricing") or {}
        if not isinstance(pricing, Mapping):
            continue
        pkind = pricing.get("kind")
        if pkind == "time_series" and isinstance(pricing.get("path"), str):
            p = pricing["path"].strip()
            if p and p not in seen:
                seen.add(p)
                paths.append(p)
        elif pkind == "monthly_daily" and isinstance(pricing.get("months"), Mapping):
            for m_entry in pricing["months"].values():
                if isinstance(m_entry, Mapping) and isinstance(m_entry.get("path"), str):
                    p = m_entry["path"].strip()
                    if p and p not in seen:
                        seen.add(p)
                        paths.append(p)
    return paths


def _detect_currency(econ: Mapping[str, Any], bundled_files: Mapping[str, bytes] | None) -> str | None:
    for item in econ.get("construction") or ():
        if isinstance(item, Mapping):
            fixed = item.get("fixed")
            if isinstance(fixed, Mapping) and isinstance(fixed.get("unit"), str):
                cur = extract_currency(fixed["unit"])
                if cur:
                    return cur
            for lin in item.get("linear") or ():
                if isinstance(lin, Mapping) and isinstance(lin.get("unit_cost"), Mapping):
                    u = lin["unit_cost"].get("unit")
                    if isinstance(u, str):
                        cur = extract_currency(u)
                        if cur:
                            return cur
    for item in econ.get("maintenance") or ():
        if isinstance(item, Mapping):
            uc = item.get("unit_cost")
            if isinstance(uc, Mapping) and isinstance(uc.get("unit"), str):
                cur = extract_currency(uc["unit"])
                if cur:
                    return cur
            sched = item.get("schedule")
            if isinstance(sched, Mapping):
                for val in sched.values():
                    if isinstance(val, Mapping) and isinstance(val.get("unit"), str):
                        cur = extract_currency(val["unit"])
                        if cur:
                            return cur
    for entry in (econ.get("energy_tariffs") or {}).values():
        if isinstance(entry, Mapping):
            pricing = entry.get("pricing") or {}
            if isinstance(pricing, Mapping):
                val = pricing.get("value")
                if isinstance(val, Mapping) and isinstance(val.get("unit"), str):
                    cur = extract_currency(val["unit"])
                    if cur:
                        return cur
                sm = pricing.get("series_meta")
                if isinstance(sm, Mapping) and isinstance(sm.get("unit"), str):
                    cur = extract_currency(sm["unit"])
                    if cur:
                        return cur
                for tier in pricing.get("tiers") or ():
                    if isinstance(tier, Mapping) and isinstance(tier.get("price"), Mapping):
                        u = tier["price"].get("unit")
                        if isinstance(u, str):
                            cur = extract_currency(u)
                            if cur:
                                return cur
            mcc = entry.get("max_capacity_charge")
            if isinstance(mcc, Mapping) and isinstance(mcc.get("rate"), Mapping):
                u = mcc["rate"].get("unit")
                if isinstance(u, str):
                    cur = extract_currency(u)
                    if cur:
                        return cur
    if bundled_files:
        for rel_path in _econ_referenced_price_paths(econ):
            raw_bytes = bundled_files.get(rel_path)
            if raw_bytes is not None and _is_price_series_csv(raw_bytes):
                _, unit, _ = _parse_price_series_csv(raw_bytes, label=rel_path)
                cur = extract_currency(unit)
                if cur:
                    return cur
    return None


def _summarize_seed_datasets(bundled_files: Mapping[str, bytes] | None) -> list[dict[str, Any]]:
    summaries: list[dict[str, Any]] = []
    for rel_path, raw_bytes in sorted((bundled_files or {}).items()):
        if not rel_path.endswith(".csv"):
            continue
        if _is_price_series_csv(raw_bytes):
            res, unit, values = _parse_price_series_csv(raw_bytes, label=rel_path)
            summaries.append(
                {
                    "path": rel_path,
                    "kind": "price_series",
                    "resolution": res,
                    "point_count": len(values),
                    "unit": unit,
                }
            )
        elif _is_device_data_csv(raw_bytes):
            meta, units, data_cols, rows = _parse_device_data_csv(raw_bytes, label=rel_path)
            summaries.append(
                {
                    "path": rel_path,
                    "kind": "device_data",
                    "resolution": meta["resolution"],
                    "point_count": len(rows),
                    "columns": [{"name": col, "unit": units.get(col, "-")} for col in data_cols],
                }
            )
    return summaries


def build_device_summary(
    doc: Mapping[str, Any],
    *,
    bundled_files: Mapping[str, bytes] | None = None,
) -> dict[str, Any]:
    """Extract read-only `device_summary` market card projection matching market-index-1.0.0.schema.json."""
    dev = doc["device"]
    ifaces = doc.get("interfaces") or {}
    props = doc.get("properties") or {}

    carriers = list(dict.fromkeys(str(iface["carrier"]) for iface in ifaces.values()))
    ports: list[dict[str, Any]] = []
    for iid, iface in ifaces.items():
        port_entry: dict[str, Any] = {
            "id": str(iid),
            "type": str(iface.get("type") or "blind"),
            "carrier": str(iface["carrier"]),
            "unit": str(iface["unit"]),
        }
        lbl = _summary_label(iface.get("engineering_semantics"))
        if lbl is not None:
            port_entry["label"] = lbl
        ports.append(port_entry)

    key_properties: list[dict[str, Any]] = []
    for pid, prop in list(props.items())[:6]:
        prop_entry: dict[str, Any] = {
            "id": str(pid),
            "value": prop["value"],
            "unit": str(prop["unit"]),
        }
        lbl = _summary_label(prop.get("engineering_semantics"))
        if lbl is not None:
            prop_entry["label"] = lbl
        key_properties.append(prop_entry)

    econ = doc.get("economics") or {}
    reg_econ = doc.get("regional_economics") or {}
    has_econ = bool(econ) or bool(reg_econ)
    econ_summary: dict[str, Any] | None = None
    reg_summary: dict[str, Any] | None = None
    supported_regions: list[str] = []

    def _sum_block(block: Mapping[str, Any], region_code: str | None = None) -> dict[str, Any]:
        currency = _detect_currency(block, bundled_files)
        construction_sum: list[dict[str, Any]] = []
        for item in block.get("construction") or []:
            c_entry: dict[str, Any] = {"id": item["id"]}
            if item.get("fixed") is not None:
                c_entry["fixed"] = dict(item["fixed"])
            if item.get("linear"):
                c_entry["linear"] = [
                    {"property": f["property"], "unit_cost": dict(f["unit_cost"])}
                    for f in item["linear"]
                ]
            construction_sum.append(c_entry)

        maintenance_sum: list[dict[str, Any]] = []
        for item in block.get("maintenance") or []:
            m_entry: dict[str, Any] = {"id": item["id"], "kind": item["kind"]}
            if item.get("property") is not None:
                m_entry["property"] = item["property"]
            if item.get("unit_cost") is not None:
                m_entry["unit_cost"] = dict(item["unit_cost"])
            if item.get("interface") is not None:
                m_entry["interface"] = item["interface"]
            if isinstance(item.get("schedule"), Mapping):
                m_entry["schedule_count"] = len(item["schedule"])
            maintenance_sum.append(m_entry)

        tariff_sum: list[dict[str, Any]] = []
        for iface_id, entry in sorted((block.get("energy_tariffs") or {}).items()):
            pricing = entry.get("pricing") or {}
            t_entry: dict[str, Any] = {
                "interface": iface_id,
                "direction": entry["direction"],
                "pricing_kind": pricing["kind"],
                "has_max_capacity_charge": entry.get("max_capacity_charge") is not None,
            }
            if pricing["kind"] == "constant" and "value" in pricing:
                t_entry["value"] = dict(pricing["value"])
            tariff_sum.append(t_entry)

        qr = region_code or (
            block.get("quote_region") if isinstance(block.get("quote_region"), str) else None
        )
        return {
            **({"currency": currency} if currency is not None else {}),
            "quote_region": qr,
            "price_basis": block.get("price_basis") if isinstance(block.get("price_basis"), str) else None,
            "construction": construction_sum,
            "maintenance": maintenance_sum,
            "energy_tariffs": tariff_sum,
        }

    if isinstance(reg_econ, Mapping) and reg_econ:
        reg_summary = {}
        for r_code, r_block in reg_econ.items():
            if (
                re.fullmatch(r"^[A-Z]{2}(?:-[A-Za-z0-9]+)?$", str(r_code))
                and str(r_code) != "CUSTOM"
                and isinstance(r_block, Mapping)
            ):
                supported_regions.append(str(r_code))
                reg_summary[str(r_code)] = _sum_block(r_block, region_code=str(r_code))
    elif econ:
        econ_summary = _sum_block(econ)
        qr = econ.get("quote_region")
        if isinstance(qr, str) and qr != "CUSTOM" and re.fullmatch(r"^[A-Z]{2}(?:-[A-Za-z0-9]+)?$", qr):
            supported_regions.append(qr)

    return {
        "category": str(dev["category"]),
        "tier": str(dev.get("tier") or "generic"),
        "tags": [str(t).strip() for t in (dev.get("tags") or ())],
        "asset_origin": doc.get("asset_origin") or "new",
        "carriers": carriers,
        "ports": ports,
        "key_properties": key_properties,
        "has_economics": has_econ,
        "economics_summary": econ_summary,
        "supported_regions": supported_regions,
        "regional_economics_summary": reg_summary,
        "seed_datasets": _summarize_seed_datasets(bundled_files),
    }
