"""Single-source public format rules shared by pIES Backend, Market Gateway, and pIES-Market.

Zero business or domain dependencies: uses only Python standard library and PyYAML.
pIES-Market checks out this package at the pIES revision pinned in contracts.ref.

Scope (Public Format Layer):
- Strict YAML 1.2 Core SafeLoader (forbids anchors, aliases, merge keys, duplicate
  keys, and multi-document streams; preserves YAML 1.2 plain scalar line folding,
  YAML 1.2 booleans, and YAML 1.2 decimal/0o/0x integer parsing).
- Recursive finite-number JSON/YAML guard (rejects NaN / Inf / -Inf).
- Safe relative POSIX path and ZIP archive entry name validation (ZipSlip guard).
- Strict SemVer (``MAJOR.MINOR.PATCH``) parser.
- Safe UTF-8 ``<svg>`` sanitizer (forbids DOCTYPE/ENTITY, scripts, event handlers,
  ``<foreignObject>``, and ``javascript:`` / ``data:text/html`` URIs).
- Minimal bundled CSV schema-header preflight (``# schema:`` + ``# schema_version:``
  for ``ies.device-data@1.0.0`` and ``ies.price-series@1.0.0``).
- Single-source public unit vocabulary (canonical unit IDs, categories, aliases,
  multiplier prefixes, dimensions, and currencies — conversion math remains in Backend).
- Email normalization and submission version-label helpers.
"""

from __future__ import annotations

import json
import math
import re
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import Any

import yaml

__all__ = [
    "BUNDLED_CSV_SCHEMAS",
    "MAX_ARTIFACT_DOC_BYTES",
    "MAX_ARTIFACT_MEDIA_FILES",
    "MAX_ARTIFACT_MEDIA_FILE_BYTES",
    "MAX_DEVICE_ZIP_COMPRESSED_BYTES",
    "MAX_DEVICE_ZIP_ENTRIES",
    "MAX_DEVICE_ZIP_UNCOMPRESSED_BYTES",
    "MAX_PLUGIN_ZIP_COMPRESSED_BYTES",
    "MAX_PLUGIN_ZIP_ENTRIES",
    "MAX_PLUGIN_ZIP_UNCOMPRESSED_BYTES",
    "PUBLIC_AFFINE_UNITS",
    "PUBLIC_CURRENCIES",
    "PUBLIC_CURRENCY_ALIASES",
    "PUBLIC_UNIT_ALIAS_MAP",
    "PUBLIC_UNIT_DIMS",
    "PUBLIC_UNIT_DIM_BY_CATEGORY",
    "PUBLIC_UNIT_MAX_LEN",
    "PUBLIC_UNIT_MULTIPLIERS",
    "PUBLIC_UNIT_VOCABULARY",
    "PublicFormatError",
    "PublicUnitError",
    "SafeYamlError",
    "StrictYaml12SafeLoader",
    "check_archive_entry_name",
    "check_bundled_csv_schema_header",
    "check_finite_json",
    "check_relative_path",
    "device_tag_limits",
    "load_safe_yaml",
    "normalize_email",
    "parse_public_unit_dims",
    "parse_public_unit_tokens",
    "parse_semver",
    "parse_version_constraint_clauses",
    "submission_version_label",
    "validate_safe_svg",
]

_YAML12_BOOL_RE = re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$")
_YAML12_INT_RE = re.compile(r"^(?:[-+]?[0-9]+|0o[0-7]+|0x[0-9a-fA-F]+)$")
_YAML12_FLOAT_RE = re.compile(
    r"^(?:[-+]?(?:\.[0-9]+(?:[eE][-+]?[0-9]+)?|[0-9]+\.[0-9]*(?:[eE][-+]?[0-9]+)?|"
    r"[0-9]+[eE][-+]?[0-9]+)|[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN))$"
)
_YAML12_NULL_RE = re.compile(r"^(?:~|null|Null|NULL|)$")

_SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
_COMPAT_CLAUSE_RE = re.compile(r"^(>=|<=|>|<|==|!=)?\s*(\d+\.\d+\.\d+)$")
_UNIT_TOKEN_SEP_RE = re.compile(r"[·*]")
_EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
_SVG_PRE_PARSE_RE = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_SVG_UNSAFE_URI_RE = re.compile(r"(?:javascript:|data\s*:\s*text/html)", re.IGNORECASE)
_SVG_FORBIDDEN_TAGS = frozenset({"script", "foreignobject"})

BUNDLED_CSV_SCHEMAS: Mapping[str, str] = MappingProxyType(
    {
        "ies.device-data": "1.0.0",
        "ies.price-series": "1.0.0",
    }
)

# Single-source artifact delivery & package limits (distinct compressed vs uncompressed caps).
MAX_DEVICE_ZIP_COMPRESSED_BYTES: int = 16 * 1024 * 1024
MAX_DEVICE_ZIP_UNCOMPRESSED_BYTES: int = 64 * 1024 * 1024
MAX_DEVICE_ZIP_ENTRIES: int = 200

MAX_PLUGIN_ZIP_COMPRESSED_BYTES: int = 50 * 1024 * 1024
MAX_PLUGIN_ZIP_UNCOMPRESSED_BYTES: int = 200 * 1024 * 1024
MAX_PLUGIN_ZIP_ENTRIES: int = 1000

MAX_ARTIFACT_DOC_BYTES: int = 256 * 1024
MAX_ARTIFACT_MEDIA_FILES: int = 10
MAX_ARTIFACT_MEDIA_FILE_BYTES: int = 1024 * 1024

PUBLIC_UNIT_MULTIPLIERS: tuple[str, ...] = ("百", "千", "万", "亿")
PUBLIC_AFFINE_UNITS: frozenset[str] = frozenset({"C", "F"})
PUBLIC_UNIT_MAX_LEN: int = 64

PUBLIC_UNIT_DIM_BY_CATEGORY: Mapping[str, str | None] = MappingProxyType(
    {
        "energy": "energy",
        "power": "power",
        "temperature": "temperature",
        "currency": "currency",
        "duration": "time",
        "angle": "angle",
        "mass": "mass",
        "volume": "volume",
        "voltage": "voltage",
        "area": "area",
        "dimensionless": None,
    }
)

# Ordered single-source public unit vocabulary: (canonical_unit_id, category, aliases).
# Order is semantically significant: on alias collisions (e.g. "度" in both kWh and deg),
# the earlier registration wins (energy semantics take precedence over angle).
PUBLIC_UNIT_VOCABULARY: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    # Energy
    ("J", "energy", ("j", "J", "焦耳")),
    ("kJ", "energy", ("kj", "千焦")),
    ("MJ", "energy", ("mj", "兆焦")),
    ("GJ", "energy", ("gj", "吉焦")),
    ("kWh", "energy", ("kwh", "度", "千瓦时")),
    ("MWh", "energy", ("mwh",)),
    ("GWh", "energy", ("gwh",)),
    ("kcal", "energy", ("kcal",)),
    # Power
    ("W", "power", ("w", "瓦")),
    ("kW", "power", ("kw", "kwp", "kWp", "千瓦")),
    ("MW", "power", ("mw", "mwp", "MWp", "兆瓦")),
    ("GW", "power", ("gw", "吉瓦")),
    # Temperature
    ("K", "temperature", ("k", "开尔文")),
    ("C", "temperature", ("c", "℃", "摄氏度", "°c")),
    ("F", "temperature", ("f", "华氏度")),
    # Currency
    ("CNY", "currency", ("元", "人民币")),
    ("USD", "currency", ("美元",)),
    # Duration
    ("s", "duration", ("s", "sec", "秒")),
    ("min", "duration", ("分钟", "minute", "分")),
    ("h", "duration", ("时", "hour", "hr", "小时")),
    ("a", "duration", ("年", "yr", "year")),
    # Angle
    ("rad", "angle", ("rad", "弧度")),
    ("deg", "angle", ("°", "度", "degree")),
    # Mass
    ("kg", "mass", ("kg", "公斤", "千克")),
    ("t", "mass", ("t", "吨")),
    ("tCO2", "mass", ("tco2", "吨二氧化碳", "tCO₂", "tCO2e")),
    # Volume
    ("m³", "volume", ("m3", "立方米", "方")),
    ("千m³", "volume", ("千立方米",)),
    # Voltage
    ("V", "voltage", ("v", "伏")),
    ("kV", "voltage", ("kv", "千伏")),
    ("MV", "voltage", ("mv",)),
    # Area
    ("m²", "area", ("m2", "平方米", "平米")),
    # Dimensionless
    ("-", "dimensionless", ("-", "无量纲", "dimensionless", "1")),
    ("%", "dimensionless", ("%", "百分比", "percent", "pct")),
    # Extended duration
    ("d", "duration", ("d", "天", "日", "day")),
    ("月", "duration", ("月", "month", "mo")),
)

_unit_alias_map: dict[str, str] = {}
_unit_dims: dict[str, Mapping[str, int]] = {}
_currencies: set[str] = set()
_currency_aliases: dict[str, str] = {}

for _uid, _category, _aliases in PUBLIC_UNIT_VOCABULARY:
    _dim_key = PUBLIC_UNIT_DIM_BY_CATEGORY[_category]
    _dims: Mapping[str, int] = MappingProxyType({} if _dim_key is None else {_dim_key: 1})
    _tokens = (_uid, *_aliases)
    for _tok in _tokens:
        _low = _tok.lower()
        if _low not in _unit_alias_map:
            _unit_alias_map[_low] = _uid
            _unit_dims[_low] = _dims
    if _category == "currency":
        _currencies.add(_uid)
        for _tok in _tokens:
            _currency_aliases.setdefault(_tok.lower(), _uid)

PUBLIC_UNIT_ALIAS_MAP: Mapping[str, str] = MappingProxyType(_unit_alias_map)
PUBLIC_UNIT_DIMS: Mapping[str, Mapping[str, int]] = MappingProxyType(_unit_dims)
PUBLIC_CURRENCIES: frozenset[str] = frozenset(_currencies)
PUBLIC_CURRENCY_ALIASES: Mapping[str, str] = MappingProxyType(_currency_aliases)


class PublicFormatError(ValueError):
    """Base error raised when public format contract rules are violated."""


class PublicUnitError(PublicFormatError):
    """Raised when a pure unit string violates public unit grammar or affine constraints."""

    def __init__(
        self,
        message: str,
        *,
        reason: str = "invalid_unit",
        token: str = "",
        position: int = 0,
        expected: str = "",
        unit_id: str = "",
    ) -> None:
        self.reason = reason
        self.token = token
        self.position = position
        self.expected = expected
        self.unit_id = unit_id
        super().__init__(message)


class SafeYamlError(PublicFormatError):
    """Raised on invalid or unsafe YAML input (optionally carrying a 1-based line number)."""

    def __init__(self, message: str, *, line: int | None = None) -> None:
        self.line = line
        super().__init__(message)


class StrictYaml12SafeLoader(yaml.SafeLoader):
    """YAML 1.2 Core SafeLoader forbidding anchors, aliases, merge keys, and duplicate keys."""

    def compose_node(self, parent: yaml.Node | None, index: Any) -> yaml.Node:
        event = self.peek_event()
        mark = getattr(event, "start_mark", None)
        line = (mark.line + 1) if mark is not None else None
        if isinstance(event, yaml.AliasEvent):
            raise SafeYamlError("YAML aliases are forbidden", line=line)
        if getattr(event, "anchor", None) is not None:
            raise SafeYamlError("YAML anchors are forbidden", line=line)
        return super().compose_node(parent, index)

    def construct_yaml12_int(self, node: yaml.ScalarNode) -> int:
        value = self.construct_scalar(node)
        if value.startswith("0o"):
            return int(value, 8)
        if value.startswith("0x"):
            return int(value, 16)
        return int(value, 10)

    def construct_yaml12_float(self, node: yaml.ScalarNode) -> float:
        value = self.construct_scalar(node).lower()
        if value in (".inf", "+.inf"):
            return float("inf")
        if value == "-.inf":
            return float("-inf")
        if value == ".nan":
            return float("nan")
        return float(value)


def _construct_mapping_no_dups(
    loader: yaml.SafeLoader, node: yaml.MappingNode, deep: bool = False
) -> dict[Any, Any]:
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        mark = getattr(key_node, "start_mark", None)
        line = (mark.line + 1) if mark is not None else None
        if key_node.tag == "tag:yaml.org,2002:merge" or (
            isinstance(key_node, yaml.ScalarNode) and key_node.value == "<<"
        ):
            raise SafeYamlError("YAML merge key '<<' is forbidden", line=line)
        key = loader.construct_object(key_node, deep=deep)
        if key in mapping:
            raise SafeYamlError(f"Duplicate YAML mapping key: {key!r}", line=line)
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


StrictYaml12SafeLoader.yaml_implicit_resolvers = {}
for _first_char in ("~", "n", "N", ""):
    StrictYaml12SafeLoader.add_implicit_resolver(
        "tag:yaml.org,2002:null", _YAML12_NULL_RE, [_first_char]
    )
for _first_char in ("t", "T", "f", "F"):
    StrictYaml12SafeLoader.add_implicit_resolver(
        "tag:yaml.org,2002:bool", _YAML12_BOOL_RE, [_first_char]
    )
for _first_char in ("-", "+", "0", "1", "2", "3", "4", "5", "6", "7", "8", "9"):
    StrictYaml12SafeLoader.add_implicit_resolver(
        "tag:yaml.org,2002:int", _YAML12_INT_RE, [_first_char]
    )
for _first_char in ("-", "+", ".", "0", "1", "2", "3", "4", "5", "6", "7", "8", "9"):
    StrictYaml12SafeLoader.add_implicit_resolver(
        "tag:yaml.org,2002:float", _YAML12_FLOAT_RE, [_first_char]
    )

StrictYaml12SafeLoader.add_constructor(
    "tag:yaml.org,2002:int", StrictYaml12SafeLoader.construct_yaml12_int
)
StrictYaml12SafeLoader.add_constructor(
    "tag:yaml.org,2002:float", StrictYaml12SafeLoader.construct_yaml12_float
)
StrictYaml12SafeLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_mapping_no_dups,
)


def load_safe_yaml(text: str) -> Any:
    """Parse a single YAML 1.2 safe-subset document."""
    try:
        return yaml.load(text, Loader=StrictYaml12SafeLoader)
    except SafeYamlError:
        raise
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None) or getattr(exc, "context_mark", None)
        line = (mark.line + 1) if mark is not None else None
        raise SafeYamlError(str(exc), line=line) from exc


def check_finite_json(value: Any, label: str = "value") -> None:
    """Recursively reject NaN / Inf / -Inf floats in JSON/YAML-compatible trees."""
    if isinstance(value, bool) or value is None or isinstance(value, (str, int)):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise PublicFormatError(f"{label} contains non-finite float: {value!r}")
        return
    if isinstance(value, Mapping):
        for k, v in value.items():
            check_finite_json(v, f"{label}.{k}")
        return
    if isinstance(value, (list, tuple)):
        for idx, item in enumerate(value):
            check_finite_json(item, f"{label}[{idx}]")
        return


def check_relative_path(raw: object, field_name: str = "path") -> str:
    """Validate and normalize a safe relative POSIX path without traversal."""
    if not isinstance(raw, str) or not raw.strip() or "\\" in raw:
        raise PublicFormatError(f"{field_name} must be a safe relative POSIX path: {raw!r}")
    p = PurePosixPath(raw)
    if p.is_absolute() or any(part in ("", ".", "..") for part in p.parts):
        raise PublicFormatError(f"{field_name} must not escape root: {raw!r}")
    return p.as_posix()


def check_archive_entry_name(rel_posix: str) -> str:
    """Validate and normalize a ZIP archive entry path against ZipSlip traversal."""
    if (
        not rel_posix
        or rel_posix.startswith(("/", "../"))
        or "\\" in rel_posix
        or "/../" in f"/{rel_posix}/"
    ):
        raise PublicFormatError(f"Unsafe ZIP archive entry path: {rel_posix!r}")
    p = PurePosixPath(rel_posix)
    if p.is_absolute() or any(part in ("", ".", "..") for part in p.parts):
        raise PublicFormatError(f"Unsafe ZIP archive entry path: {rel_posix!r}")
    return p.as_posix()


def parse_semver(version: object) -> tuple[int, int, int]:
    """Parse a strict ``MAJOR.MINOR.PATCH`` semantic version string."""
    if not isinstance(version, str):
        raise PublicFormatError(f"Version must be a string, got {type(version).__name__}")
    match = _SEMVER_RE.fullmatch(version.strip())
    if not match:
        raise PublicFormatError(f"Invalid semantic version (expected MAJOR.MINOR.PATCH): {version!r}")
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def validate_safe_svg(raw_bytes: bytes, *, label: str = "svg") -> None:
    """Validate UTF-8 well-formed ``<svg>`` without scripts, event handlers, entities, or HTML."""
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise PublicFormatError(f"{label} must be valid UTF-8: {exc}") from exc
    if _SVG_PRE_PARSE_RE.search(text):
        raise PublicFormatError(f"{label} contains forbidden active/scriptable SVG content")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise PublicFormatError(f"{label} is not valid XML: {exc}") from exc
    tag = root.tag.rsplit("}", 1)[-1].lower()
    if tag != "svg":
        raise PublicFormatError(f"{label} root element must be <svg>, got {tag!r}")
    for elem in root.iter():
        local_tag = elem.tag.rsplit("}", 1)[-1].lower()
        if local_tag in _SVG_FORBIDDEN_TAGS:
            raise PublicFormatError(
                f"{label} contains forbidden active/scriptable SVG content: <{local_tag}>"
            )
        for attr_name, attr_val in elem.attrib.items():
            local_attr = attr_name.rsplit("}", 1)[-1].lower()
            if local_attr.startswith("on"):
                raise PublicFormatError(
                    f"{label} contains forbidden active/scriptable SVG content: {local_attr}"
                )
            cleaned_val = re.sub(r"[\s\x00-\x1f]+", "", attr_val)
            if _SVG_UNSAFE_URI_RE.search(cleaned_val):
                raise PublicFormatError(f"{label} contains forbidden active/scriptable SVG content")


def check_bundled_csv_schema_header(
    raw_bytes: bytes,
    *,
    label: str = "csv",
) -> tuple[str, str]:
    """Minimal public-format preflight for bundled ``data/*.csv`` schema headers.

    Verifies non-empty UTF-8 text and required leading ``# schema:`` and
    ``# schema_version:`` comment headers (``ies.device-data@1.0.0`` or
    ``ies.price-series@1.0.0``, forbidding UTF-8 BOM on ``ies.device-data``).
    Deep row/unit/economics semantics remain in downstream domain validators.
    """
    if not raw_bytes or not raw_bytes.strip():
        raise PublicFormatError(f"{label}: bundled CSV file is empty")
    has_bom = raw_bytes.startswith(b"\xef\xbb\xbf")
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise PublicFormatError(f"{label}: bundled CSV must be valid UTF-8: {exc}") from exc

    meta: dict[str, str] = {}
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
        key = key.strip()
        if key in ("schema", "schema_version"):
            if key in meta:
                raise PublicFormatError(f"{label}: duplicate CSV header key {key!r}")
            meta[key] = val.strip()

    schema = meta.get("schema")
    schema_version = meta.get("schema_version")
    if not schema or not schema_version:
        raise PublicFormatError(
            f"{label}: bundled CSV must declare '# schema:' and '# schema_version:' headers"
        )
    expected_version = BUNDLED_CSV_SCHEMAS.get(schema)
    if expected_version is None:
        raise PublicFormatError(
            f"{label}: unsupported bundled CSV schema {schema!r} "
            f"(expected one of {sorted(BUNDLED_CSV_SCHEMAS)!r})"
        )
    if schema_version != expected_version:
        raise PublicFormatError(
            f"{label}: unsupported schema_version {schema_version!r} for {schema!r} "
            f"(expected {expected_version!r})"
        )
    if schema == "ies.device-data" and has_bom:
        raise PublicFormatError(f"{label}: UTF-8 BOM is forbidden in ies.device-data")
    return schema, schema_version


def _match_public_unit_token(token: str) -> tuple[str, str] | None:
    """Match a single pure unit token to ``(multiplier_prefix, canonical_unit_id)``."""
    uid = PUBLIC_UNIT_ALIAS_MAP.get(token.lower())
    if uid is not None:
        return ("", uid)
    for mult in sorted(PUBLIC_UNIT_MULTIPLIERS, key=len, reverse=True):
        if token.startswith(mult):
            rest = token[len(mult) :]
            if not rest:
                continue
            uid = PUBLIC_UNIT_ALIAS_MAP.get(rest.lower())
            if uid is not None:
                return (mult, uid)
    return None


def parse_public_unit_tokens(
    unit_string: str,
) -> tuple[tuple[tuple[str, str], ...], tuple[tuple[str, str], ...]]:
    """Stateless pure unit string parser returning ``(numerator, denominator)`` token tuples.

    Each item is ``(multiplier_prefix, canonical_unit_id)`` (e.g. ``("万", "m³")`` or
    ``("", "kW")``). Enforces single-source public unit syntax:
    - Trimmed length in 1..64; parentheses, empty segments/tokens, and numeric prefixes rejected.
    - ``a/b/c`` normalized to ``a/(b·c)``; ``·`` and ``*`` multiply tokens within a side.
    - Full symbol match precedes Chinese multiplier prefix match; alias precedence preserved.
    - After alias normalization, affine temperature units (``C``, ``F``) may only appear
      standalone (never in compound units or denominators); ``K`` may combine freely.
    """
    if not isinstance(unit_string, str):
        raise PublicUnitError(
            f"Unit must be a string, got {type(unit_string).__name__}",
            reason="invalid_type",
            expected="非空单位串",
        )
    s = unit_string.strip()
    if not s:
        raise PublicUnitError("单位串为空", reason="empty", position=0, expected="非空单位串")
    if len(s) > PUBLIC_UNIT_MAX_LEN:
        raise PublicUnitError(
            f"单位串过长({len(s)} 字符)",
            reason="too_long",
            position=0,
            expected=f"长度 ≤ {PUBLIC_UNIT_MAX_LEN}",
        )
    if "(" in s or ")" in s:
        pos = s.find("(") if "(" in s else s.find(")")
        raise PublicUnitError(
            f"单位串不允许括号: {s!r}",
            reason="parentheses",
            position=pos,
            expected="无括号",
        )

    def _parse_side(part: str) -> list[tuple[str, str]]:
        raw = _UNIT_TOKEN_SEP_RE.split(part)
        if not part or any(t == "" for t in raw):
            raise PublicUnitError(
                f"单位串存在空 token: {part!r}",
                reason="empty_token",
                position=0,
                expected="token 非空",
            )
        out: list[tuple[str, str]] = []
        for token in raw:
            matched = _match_public_unit_token(token)
            if matched is None:
                raise PublicUnitError(
                    f"无法识别的单位符号: {token!r}",
                    reason="unknown_token",
                    token=token,
                    position=unit_string.find(token),
                    expected="已注册单位或其别名",
                )
            out.append(matched)
        return out

    parts = s.split("/")
    if len(parts) == 1:
        numerator = _parse_side(parts[0])
        denominator: list[tuple[str, str]] = []
    else:
        if any(seg == "" for seg in parts):
            raise PublicUnitError(
                f"除法段存在空 token: {s!r}",
                reason="empty_segment",
                position=0,
                expected="token 非空",
            )
        numerator = _parse_side(parts[0])
        denominator = []
        for segment in parts[1:]:
            denominator.extend(_parse_side(segment))

    if not numerator:
        raise PublicUnitError(
            f"分子为空: {s!r}",
            reason="empty_numerator",
            position=0,
            expected="分子非空",
        )

    all_tokens = numerator + denominator
    if len(all_tokens) > 1:
        for mult, uid in all_tokens:
            if uid in PUBLIC_AFFINE_UNITS:
                tok = mult + uid
                raise PublicUnitError(
                    f"仿射单位 {uid!r} 禁止进入复合/分母,应独立出现",
                    reason="affine_compound",
                    token=tok,
                    unit_id=uid,
                    position=unit_string.find(tok),
                    expected="温度(C/F)独立书写",
                )

    return tuple(numerator), tuple(denominator)


def parse_public_unit_dims(unit_string: str) -> dict[str, int]:
    """Parse a pure public unit string into dimension exponents."""
    numerator, denominator = parse_public_unit_tokens(unit_string)
    dims: dict[str, int] = {}
    for sign, tokens in ((1, numerator), (-1, denominator)):
        for _, uid in tokens:
            for dim_key, exp in PUBLIC_UNIT_DIMS[uid.lower()].items():
                nv = dims.get(dim_key, 0) + sign * exp
                if nv == 0:
                    dims.pop(dim_key, None)
                else:
                    dims[dim_key] = nv
    return dims


def parse_version_constraint_clauses(
    constraint: object,
    *,
    target_name: str = "pies",
) -> tuple[tuple[str, tuple[int, int, int]], ...]:
    """Parse comma-separated semver range clauses without evaluating against a runtime version."""
    if not isinstance(constraint, str) or not constraint.strip():
        raise PublicFormatError(f"compatibility.{target_name} constraint must be a non-empty string")
    clauses: list[tuple[str, tuple[int, int, int]]] = []
    for raw_part in constraint.split(","):
        clause = raw_part.strip()
        if not clause:
            raise PublicFormatError(
                f"compatibility.{target_name} contains empty clause: {constraint!r}"
            )
        match = _COMPAT_CLAUSE_RE.fullmatch(clause)
        if not match:
            raise PublicFormatError(
                f"Invalid compatibility.{target_name} clause: {clause!r}"
            )
        op = match.group(1) or "=="
        clauses.append((op, parse_semver(match.group(2))))
    return tuple(clauses)


@lru_cache(maxsize=1)
def device_tag_limits() -> tuple[int, int]:
    """Return ``(max_tags, max_tag_length)`` directly from ``device-model-1.0.0.schema.json``."""
    schema_path = Path(__file__).resolve().parent / "schemas" / "device-model-1.0.0.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    tags_schema = schema["properties"]["device"]["properties"]["tags"]
    return int(tags_schema["maxItems"]), int(tags_schema["items"]["maxLength"])


def normalize_email(email: object) -> str:
    """Normalize and syntax-check an email address."""
    if not isinstance(email, str):
        raise PublicFormatError("Email must be a string")
    cleaned = email.strip().lower()
    if not cleaned or not _EMAIL_RE.fullmatch(cleaned):
        raise PublicFormatError(f"Invalid email address: {email!r}")
    return cleaned


def submission_version_label(submission: Mapping[str, Any]) -> str:
    """Return canonical version directory label (``r<N>`` for device_model, ``<semver>`` for plugins)."""
    if submission.get("kind") == "device_model":
        return f"r{submission['revision']}"
    return str(submission["version"])
