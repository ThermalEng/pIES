"""Self-contained YAML, JSON Schema, identity, email normalization, and archive preflight helpers."""

from __future__ import annotations

import csv
import io
import json
import math
import os
import re
import stat
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import Any

import yaml
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

PUBLISHERS_SCHEMA = "ies.publishers"
PUBLISHERS_VERSION = "1.0.0"

MARKET_SUBMISSION_SCHEMA = "ies.market-submission"
MARKET_SUBMISSION_VERSION = "1.0.0"

PLUGIN_SCHEMA = "ies.algorithm-plugin"
PLUGIN_SCHEMA_VERSION = "1.0.0"
PLUGIN_KINDS: tuple[str, ...] = ("predictor", "generator", "solver", "evaluator", "algorithm")

ARTIFACT_KIND_TYPES: Mapping[str, str] = MappingProxyType(
    {
        "device_model": "device",
        "predictor": "predictor",
        "generator": "generator",
        "solver": "solver",
        "evaluator": "evaluator",
        "algorithm": "algorithm",
    }
)
RESERVED_PUBLISHERS: frozenset[str] = frozenset({"ies", "user", "admin", "system", "official"})
FORBIDDEN_REGISTRY_PUBLISHERS: frozenset[str] = frozenset({"user", "admin", "system", "official"})

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_SEGMENT_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_PUBLIC_NAMESPACE_RE = re.compile(r"^[0-9a-hjkmnp-tv-z]{12}$")
_SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
_COMPAT_CLAUSE_RE = re.compile(r"^(>=|<=|>|<|==|!=)?\s*(\d+\.\d+\.\d+)$")
_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")
_FORBIDDEN_FILENAMES = frozenset({"dockerfile", ".dockerignore"})
_DEVICE_DOC_NAMES = frozenset(
    {"README.md", "README.zh-CN.md", "CHANGELOG.md", "CHANGELOG.zh-CN.md"}
)
_MEDIA_EXTS = frozenset({".svg", ".png", ".jpg", ".jpeg", ".webp"})
_MAX_MEDIA_FILES = 10
_MAX_MEDIA_FILE_BYTES = 1024 * 1024
_MAX_DOC_BYTES = 256 * 1024
_MAX_ZIP_ENTRIES = 200
_SVG_PRE_PARSE_RE = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_SVG_UNSAFE_URI_RE = re.compile(r"(?:javascript:|data\s*:\s*text/html)", re.IGNORECASE)
_SVG_FORBIDDEN_TAGS = frozenset({"script", "foreignobject"})
_DAY_POINTS: dict[str, int] = {"15min": 96, "30min": 48, "1h": 24}
_STEP_INT_RE = re.compile(r"^(?:0|[1-9][0-9]*)$")
_LOCAL_ID_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_ID_RE = re.compile(r"^[a-z0-9]+([._-][a-z0-9]+)*$")
_CURRENCIES = {"cny": "CNY", "元": "CNY", "人民币": "CNY", "usd": "USD", "美元": "USD"}

_YAML12_BOOL_RE = re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$")
_YAML12_INT_RE = re.compile(r"^(?:[-+]?[0-9]+|0o[0-7]+|0x[0-9a-fA-F]+)$")
_YAML12_FLOAT_RE = re.compile(
    r"^(?:[-+]?(?:\.[0-9]+(?:[eE][-+]?[0-9]+)?|[0-9]+\.[0-9]*(?:[eE][-+]?[0-9]+)?|"
    r"[0-9]+[eE][-+]?[0-9]+)|[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN))$"
)
_YAML12_NULL_RE = re.compile(r"^(?:~|null|Null|NULL|)$")


class GatewayValidationError(Exception):
    """Raised when submission input, manifest, schema, or token validation fails."""


@dataclass(frozen=True, slots=True)
class ParsedArtifactIdentity:
    """Parsed canonical namespace identity for device models and algorithm plugins."""

    id: str
    scope: str
    publisher: str
    public_namespace: str | None
    artifact_type: str
    slug: str


@dataclass(frozen=True, slots=True)
class GatewayDevicePackage:
    """Read-only preflight view of a `.device.zip` archive."""

    artifact_id: str
    yaml_filename: str
    yaml_bytes: bytes
    device_doc: dict[str, Any]
    meta_raw: dict[str, Any] | None
    docs: Mapping[str, bytes]
    assets: Mapping[str, bytes]
    bundled_data: Mapping[str, bytes]


@dataclass(frozen=True, slots=True)
class GatewayPluginManifest:
    """Read-only preflight view of `plugin.yaml` (`ies.algorithm-plugin@1.0.0`)."""

    plugin_id: str
    version: str
    kind: str
    name: Mapping[str, str]
    description: str
    license: str
    compatibility: Mapping[str, str]
    consumes: tuple[str, ...]
    produces: tuple[str, ...]


def _contracts_schemas_dir() -> Path:
    candidates: list[Path] = []
    if env_dir := os.environ.get("IESPLAN_CONTRACTS_SCHEMA_DIR"):
        candidates.append(Path(env_dir))
    if repo_root := os.environ.get("PIES_REPO_ROOT"):
        candidates.append(Path(repo_root) / "contracts" / "schemas")
    here = Path(__file__).resolve()
    for parent in here.parents:
        candidate = parent / "contracts" / "schemas"
        if candidate not in candidates:
            candidates.append(candidate)
    candidates.append(Path("/app/contracts/schemas"))
    for path in candidates:
        if path.is_dir():
            return path
    raise GatewayValidationError("Unable to locate single-source contracts/schemas directory")


@lru_cache(maxsize=16)
def load_contract_schema(filename: str) -> dict[str, Any]:
    path = _contracts_schemas_dir() / filename
    if not path.is_file():
        raise GatewayValidationError(f"Contract schema missing: {filename}")
    return json.loads(path.read_text(encoding="utf-8"))


class _Yaml12SafeLoader(yaml.SafeLoader):
    """SafeLoader configured with YAML 1.2 Core scalars and safe-subset restrictions."""

    yaml_implicit_resolvers: dict[str, list[tuple[str, re.Pattern[str]]]] = {}

    def compose_node(self, parent: yaml.Node | None, index: Any) -> yaml.Node:
        event = self.peek_event()
        if isinstance(event, yaml.AliasEvent):
            raise GatewayValidationError("YAML aliases are forbidden")
        if getattr(event, "anchor", None) is not None:
            raise GatewayValidationError("YAML anchors are forbidden")
        return super().compose_node(parent, index)

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
        if not isinstance(node, yaml.MappingNode):
            raise yaml.constructor.ConstructorError(
                None, None, f"expected a mapping node, but found {node.id}", node.start_mark
            )
        seen_keys: set[Any] = set()
        for key_node, _ in node.value:
            if key_node.tag == "tag:yaml.org,2002:merge" or (
                isinstance(key_node, yaml.ScalarNode)
                and key_node.style is None
                and key_node.value == "<<"
            ):
                raise GatewayValidationError("YAML merge key '<<' is forbidden")
            key = self.construct_object(key_node, deep=deep)
            try:
                is_dup = key in seen_keys
            except TypeError as exc:
                raise GatewayValidationError(f"Unhashable YAML mapping key: {key!r}") from exc
            if is_dup:
                raise GatewayValidationError(f"Duplicate YAML key: {key!r}")
            seen_keys.add(key)
        return super().construct_mapping(node, deep=deep)


_Yaml12SafeLoader.add_implicit_resolver(
    "tag:yaml.org,2002:null", _YAML12_NULL_RE, ["~", "n", "N", ""]
)
_Yaml12SafeLoader.add_implicit_resolver("tag:yaml.org,2002:bool", _YAML12_BOOL_RE, list("tTfF"))
_Yaml12SafeLoader.add_implicit_resolver(
    "tag:yaml.org,2002:int", _YAML12_INT_RE, list("-+0123456789")
)
_Yaml12SafeLoader.add_implicit_resolver(
    "tag:yaml.org,2002:float", _YAML12_FLOAT_RE, list("-+0123456789.")
)


def _construct_yaml12_int(loader: _Yaml12SafeLoader, node: yaml.ScalarNode) -> int:
    value = loader.construct_scalar(node)
    if value.startswith("0x"):
        return int(value, 16)
    if value.startswith("0o"):
        return int(value[2:], 8)
    return int(value, 10)


def _construct_yaml12_float(loader: _Yaml12SafeLoader, node: yaml.ScalarNode) -> float:
    value = loader.construct_scalar(node).lower()
    if value in (".inf", "+.inf"):
        return float("inf")
    if value == "-.inf":
        return float("-inf")
    if value == ".nan":
        return float("nan")
    return float(value)


def _construct_yaml12_bool(loader: _Yaml12SafeLoader, node: yaml.ScalarNode) -> bool:
    return loader.construct_scalar(node).lower() == "true"


_Yaml12SafeLoader.add_constructor("tag:yaml.org,2002:int", _construct_yaml12_int)
_Yaml12SafeLoader.add_constructor("tag:yaml.org,2002:float", _construct_yaml12_float)
_Yaml12SafeLoader.add_constructor("tag:yaml.org,2002:bool", _construct_yaml12_bool)


def check_finite_json(value: Any, label: str = "json") -> None:
    if isinstance(value, float) and not math.isfinite(value):
        raise GatewayValidationError(f"Non-finite float is forbidden in {label}")
    if isinstance(value, Mapping):
        for k, v in value.items():
            check_finite_json(k, label)
            check_finite_json(v, label)
    elif isinstance(value, (list, tuple)):
        for item in value:
            check_finite_json(item, label)


def load_safe_yaml(text: str) -> Any:
    """Parse YAML text via YAML 1.2 Core SafeLoader and reject non-finite floats."""
    if not isinstance(text, str):
        raise TypeError("YAML input must be a str")
    try:
        loaded = yaml.load(text, Loader=_Yaml12SafeLoader)
    except yaml.YAMLError as exc:
        raise GatewayValidationError(f"Invalid YAML syntax: {exc}") from exc
    check_finite_json(loaded, "yaml")
    return loaded


def check_relative_path(raw: Any, label: str = "path") -> str:
    if not isinstance(raw, str) or not raw:
        raise GatewayValidationError(f"{label} must be a non-empty relative path")
    if raw.startswith("/") or "\\" in raw or _DRIVE_PREFIX_RE.match(raw):
        raise GatewayValidationError(f"Unsafe {label}: {raw!r}")
    parts = raw.split("/")
    if "" in parts or "." in parts or ".." in parts:
        raise GatewayValidationError(f"Unsafe {label}: {raw!r}")
    return "/".join(parts)


def parse_semver(version: str) -> tuple[int, int, int]:
    if not isinstance(version, str):
        raise GatewayValidationError(f"Version must be a string, got {type(version).__name__}")
    match = _SEMVER_RE.fullmatch(version.strip())
    if not match:
        raise GatewayValidationError(f"Invalid semantic version: {version!r}")
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def validate_pies_compatibility_map(
    compat: Mapping[str, Any], *, label: str = "compatibility"
) -> dict[str, str]:
    """Validate `{ pies: '<constraint>' }` compatibility mapping (rejecting legacy `sdk` / `pies/sdk`)."""
    if not isinstance(compat, Mapping) or not compat:
        raise GatewayValidationError(f"{label} must be a non-empty object")
    extra = sorted(set(compat) - {"pies"})
    if extra:
        raise GatewayValidationError(f"{label} contains unsupported keys: {extra!r}")
    expr = compat.get("pies")
    if not isinstance(expr, str) or not expr.strip():
        raise GatewayValidationError(f"{label}.pies must be a non-empty string")
    for clause in (part.strip() for part in expr.split(",")):
        match = _COMPAT_CLAUSE_RE.fullmatch(clause)
        if not match:
            raise GatewayValidationError(f"Invalid {label}.pies constraint: {expr!r}")
        parse_semver(match.group(2))
    return {"pies": expr.strip()}


def normalize_email(email: str) -> str:
    """Validate and canonicalize an email address to lowercase trimmed form."""
    if not isinstance(email, str):
        raise GatewayValidationError("Email must be a string")
    cleaned = email.strip().lower()
    if not cleaned or any(ch.isspace() or ord(ch) < 32 for ch in cleaned):
        raise GatewayValidationError("Email contains invalid whitespace or control characters")
    if not _EMAIL_RE.fullmatch(cleaned):
        raise GatewayValidationError(f"Invalid email format: {email!r}")
    return cleaned


def parse_artifact_id(
    artifact_id: str,
    *,
    kind: str | None = None,
    allow_user_namespace: bool = True,
) -> ParsedArtifactIdentity:
    """Validate and parse `ies.<type>.<slug>`, `user.<ns>.<type>.<slug>`, or `<pub>.<type>.<slug>`."""
    if not isinstance(artifact_id, str) or not artifact_id:
        raise GatewayValidationError(f"Artifact id must be a non-empty string: {artifact_id!r}")

    expected_type: str | None = None
    if kind is not None:
        if kind not in ARTIFACT_KIND_TYPES:
            raise GatewayValidationError(f"Unsupported artifact kind: {kind!r}")
        expected_type = ARTIFACT_KIND_TYPES[kind]

    parts = artifact_id.split(".")
    if len(parts) == 4 and parts[0] == "user":
        if not allow_user_namespace:
            raise GatewayValidationError(
                f"Local user namespace id {artifact_id!r} is forbidden in public market"
            )
        _, pub_ns, art_type, slug = parts
        if not _PUBLIC_NAMESPACE_RE.fullmatch(pub_ns):
            raise GatewayValidationError(
                f"Invalid user public_namespace {pub_ns!r}; expected [0-9a-hjkmnp-tv-z]{{12}}"
            )
        scope = "user"
        publisher = f"user.{pub_ns}"
        public_namespace: str | None = pub_ns
    elif len(parts) == 3:
        prefix, art_type, slug = parts
        if not _SEGMENT_RE.fullmatch(prefix):
            raise GatewayValidationError(f"Invalid publisher prefix in id {artifact_id!r}: {prefix!r}")
        if prefix == "ies":
            scope = "official"
        elif prefix in RESERVED_PUBLISHERS:
            raise GatewayValidationError(
                f"Publisher prefix {prefix!r} in id {artifact_id!r} is reserved"
            )
        else:
            scope = "publisher"
        publisher = prefix
        public_namespace = None
    else:
        raise GatewayValidationError(
            f"Invalid artifact id format {artifact_id!r}; expected 'ies.<type>.<slug>', "
            "'user.<ns>.<type>.<slug>', or '<publisher>.<type>.<slug>'"
        )

    if not _SEGMENT_RE.fullmatch(art_type):
        raise GatewayValidationError(f"Invalid artifact type segment in {artifact_id!r}: {art_type!r}")
    if expected_type is not None and art_type != expected_type:
        raise GatewayValidationError(
            f"Artifact id {artifact_id!r} type {art_type!r} does not match kind {kind!r} "
            f"(expected {expected_type!r})"
        )
    if art_type not in ARTIFACT_KIND_TYPES.values():
        raise GatewayValidationError(f"Unknown artifact type segment in {artifact_id!r}: {art_type!r}")
    if not _SEGMENT_RE.fullmatch(slug):
        raise GatewayValidationError(f"Invalid slug in artifact id {artifact_id!r}: {slug!r}")

    return ParsedArtifactIdentity(
        id=artifact_id,
        scope=scope,
        publisher=publisher,
        public_namespace=public_namespace,
        artifact_type=art_type,
        slug=slug,
    )


def _validate_safe_svg(raw_bytes: bytes, *, label: str) -> None:
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise GatewayValidationError(f"{label} must be valid UTF-8: {exc}") from exc
    if _SVG_PRE_PARSE_RE.search(text):
        raise GatewayValidationError(f"{label} contains forbidden active/scriptable SVG content")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise GatewayValidationError(f"{label} is not valid XML: {exc}") from exc
    if root.tag.rsplit("}", 1)[-1].lower() != "svg":
        raise GatewayValidationError(f"{label} root element must be <svg>")
    for elem in root.iter():
        if elem.tag.rsplit("}", 1)[-1].lower() in _SVG_FORBIDDEN_TAGS:
            raise GatewayValidationError(f"{label} contains forbidden SVG element")
        for attr_name, attr_val in elem.attrib.items():
            if attr_name.rsplit("}", 1)[-1].lower().startswith("on"):
                raise GatewayValidationError(f"{label} contains forbidden SVG event handler")
            cleaned = re.sub(r"[\s\x00-\x1f]+", "", attr_val)
            if _SVG_UNSAFE_URI_RE.search(cleaned):
                raise GatewayValidationError(f"{label} contains unsafe SVG URI")


def _extract_currency(unit: str) -> str | None:
    head = (unit or "").strip().split("/", 1)[0].strip().lower()
    return _CURRENCIES.get(head)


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
        if ":" in body:
            k, _, v = body.partition(":")
            if k.strip() == "schema":
                return v.strip()
    return None


def _validate_device_data_csv(
    raw_bytes: bytes, *, label: str
) -> tuple[dict[str, str], dict[str, str], tuple[str, ...], int]:
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise GatewayValidationError(f"{label}: invalid UTF-8 ({exc})") from exc
    if text.startswith("\ufeff"):
        raise GatewayValidationError(f"{label}: UTF-8 BOM is forbidden")
    if "\r" in text:
        raise GatewayValidationError(f"{label}: CRLF line endings are forbidden; use LF")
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
                raise GatewayValidationError(f"{label}: malformed metadata line {line!r}")
            key, val = body.split(":", 1)
            key, val = key.strip(), val.strip()
            if key == "device_id":
                raise GatewayValidationError(f"{label}: retired '# device_id:' metadata is forbidden")
            if key in meta:
                raise GatewayValidationError(f"{label}: duplicate metadata key {key!r}")
            meta[key] = val
            if key.startswith("unit."):
                col = key[5:]
                if not col:
                    raise GatewayValidationError(f"{label}: empty column name in {key!r}")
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
                raise GatewayValidationError(f"{label}: unknown metadata key {key!r}")
            continue
        header_idx = idx
        break
    if header_idx is None:
        raise GatewayValidationError(f"{label}: missing CSV header")
    for req in ("schema", "schema_version", "dataset_id", "source_mode", "resolution"):
        if req not in meta:
            raise GatewayValidationError(f"{label}: missing metadata {req!r}")
    if meta["schema"] != "ies.device-data" or meta["schema_version"] != "1.0.0":
        raise GatewayValidationError(f"{label}: expected ies.device-data@1.0.0")
    if not _ID_RE.fullmatch(meta["dataset_id"]):
        raise GatewayValidationError(f"{label}: invalid dataset_id {meta['dataset_id']!r}")
    if meta["source_mode"] not in ("data_repeat", "data_full", "data_predict"):
        raise GatewayValidationError(f"{label}: invalid source_mode {meta['source_mode']!r}")
    if meta["resolution"] not in _DAY_POINTS:
        raise GatewayValidationError(f"{label}: invalid resolution {meta['resolution']!r}")
    header = tuple(c.strip().lower() for c in next(csv.reader([lines[header_idx]])))
    if not header or header[0] != "step" or len(set(header)) != len(header):
        raise GatewayValidationError(f"{label}: invalid CSV header {header!r}")
    data_cols = header[1:]
    if not data_cols:
        raise GatewayValidationError(f"{label}: at least one data column required")
    for col in data_cols:
        if not _LOCAL_ID_RE.fullmatch(col) or col not in units or not units[col].strip():
            raise GatewayValidationError(f"{label}: missing or invalid unit declaration for {col!r}")
    extra_u = sorted(set(units) - set(data_cols))
    if extra_u:
        raise GatewayValidationError(f"{label}: unknown unit declarations {extra_u!r}")
    row_count = 0
    for row in csv.reader(io.StringIO("\n".join(lines[header_idx + 1 :]))):
        if not row or all(not c.strip() for c in row):
            continue
        if row[0].lstrip().startswith("#") or len(row) != len(header):
            raise GatewayValidationError(f"{label}: invalid CSV row at step {row_count}")
        if not _STEP_INT_RE.fullmatch(row[0].strip()) or int(row[0].strip()) != row_count:
            raise GatewayValidationError(f"{label}: non-sequential step at row {row_count}")
        for cell in row[1:]:
            try:
                v = float(cell.strip())
            except ValueError as exc:
                raise GatewayValidationError(f"{label}: invalid number {cell!r}") from exc
            if not math.isfinite(v):
                raise GatewayValidationError(f"{label}: non-finite number {cell!r}")
        row_count += 1
    if row_count == 0:
        raise GatewayValidationError(f"{label}: CSV must contain at least one row")
    if meta["source_mode"] == "data_repeat":
        day = _DAY_POINTS[meta["resolution"]]
        if row_count not in (day, day * 7, day * 365, day * 366):
            raise GatewayValidationError(f"{label}: invalid data_repeat length {row_count}")
    return meta, units, data_cols, row_count


def _validate_price_series_csv(raw_bytes: bytes, *, label: str) -> tuple[str, str, int]:
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise GatewayValidationError(f"{label}: invalid UTF-8 ({exc})") from exc
    meta: dict[str, str] = {}
    header: list[str] | None = None
    rows: list[list[str]] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            if header is not None:
                raise GatewayValidationError(f"{label}: comments forbidden after CSV header")
            body = stripped[1:].strip()
            if ":" not in body:
                continue
            key, _, val = body.partition(":")
            key = key.strip()
            if key == "device_id":
                raise GatewayValidationError(f"{label}: retired '# device_id:' metadata is forbidden")
            if key in meta:
                raise GatewayValidationError(f"{label}: duplicate metadata {key!r}")
            meta[key] = val.strip()
            continue
        cells = [c.strip() for c in stripped.split(",")]
        if header is None:
            header = cells
        else:
            rows.append(cells)
    req = ("schema", "schema_version", "resolution", "unit")
    if set(meta) != set(req):
        raise GatewayValidationError(f"{label}: invalid price metadata keys {sorted(meta)!r}")
    if meta["schema"] != "ies.price-series" or meta["schema_version"] != "1.0.0":
        raise GatewayValidationError(f"{label}: expected ies.price-series@1.0.0")
    if meta["resolution"] not in _DAY_POINTS:
        raise GatewayValidationError(f"{label}: invalid resolution {meta['resolution']!r}")
    if _extract_currency(meta["unit"]) is None:
        raise GatewayValidationError(f"{label}: invalid price unit {meta['unit']!r}")
    if header != ["step", "price"] or not rows:
        raise GatewayValidationError(f"{label}: expected non-empty step,price CSV")
    for idx, cells in enumerate(rows):
        if len(cells) != 2 or not _STEP_INT_RE.fullmatch(cells[0]) or int(cells[0]) != idx:
            raise GatewayValidationError(f"{label}: invalid step at row {idx}")
        try:
            d = Decimal(cells[1])
        except InvalidOperation as exc:
            raise GatewayValidationError(f"{label}: invalid decimal price {cells[1]!r}") from exc
        if not d.is_finite():
            raise GatewayValidationError(f"{label}: non-finite price {cells[1]!r}")
    return meta["resolution"], meta["unit"], len(rows)


def _validate_device_bundled_refs(
    doc: Mapping[str, Any],
    *,
    bundled_files: Mapping[str, bytes] | None,
) -> None:
    ifaces = doc.get("interfaces") or {}
    for iid, binding in (doc.get("predefined_interfaces") or {}).items():
        if iid not in ifaces or ifaces[iid].get("type", "blind") != "predefined":
            raise GatewayValidationError(
                f"predefined_interfaces.{iid}: interface must exist with type 'predefined'"
            )
        mode = binding.get("mode")
        if "ref" in binding or mode == "data_full":
            raise GatewayValidationError(f"predefined_interfaces.{iid}: 'ref' and 'data_full' are forbidden")
        if mode in ("data_repeat", "data_predict"):
            path_val = str(binding["path"])
            if not bundled_files or path_val not in bundled_files:
                raise GatewayValidationError(
                    f"predefined_interfaces.{iid}.path={path_val!r} missing in data/"
                )
            meta, _units, cols, _rc = _validate_device_data_csv(bundled_files[path_val], label=path_val)
            if meta["source_mode"] != mode:
                raise GatewayValidationError(
                    f"predefined_interfaces.{iid}: CSV source_mode {meta['source_mode']!r} != {mode!r}"
                )
            exp_col = binding.get("column")
            if exp_col is not None and exp_col not in cols:
                raise GatewayValidationError(
                    f"predefined_interfaces.{iid}.column={exp_col!r} missing in {path_val}"
                )
            if exp_col is None and len(cols) > 1 and iid not in cols:
                raise GatewayValidationError(
                    f"predefined_interfaces.{iid}: multi-column CSV requires "
                    f"explicit column or column {iid!r}"
                )

    econ = doc.get("economics") or {}
    if econ:
        tariffs = econ.get("energy_tariffs") or {}
        for iid, entry in tariffs.items():
            pricing = entry.get("pricing") or {}
            pkind = pricing.get("kind")
            if pkind == "time_series":
                path_val = str(pricing["path"])
                if not bundled_files or path_val not in bundled_files:
                    raise GatewayValidationError(
                        f"economics.energy_tariffs.{iid}.pricing.path={path_val!r} missing"
                    )
                res, _u, count = _validate_price_series_csv(bundled_files[path_val], label=path_val)
                day = _DAY_POINTS[res]
                if count not in (day, day * 7, day * 365):
                    raise GatewayValidationError(f"{path_val}: invalid repeat cycle length {count}")
            elif pkind == "monthly_daily":
                for mk, msrc in (pricing.get("months") or {}).items():
                    path_val = str(msrc["path"])
                    if not bundled_files or path_val not in bundled_files:
                        raise GatewayValidationError(
                            f"economics.energy_tariffs.{iid}.pricing.months.{mk}.path={path_val!r} missing"
                        )
                    res, _u, count = _validate_price_series_csv(bundled_files[path_val], label=path_val)
                    if count != _DAY_POINTS[res]:
                        raise GatewayValidationError(
                            f"{path_val}: monthly_daily requires {_DAY_POINTS[res]} rows"
                        )

    for rel_path, raw_bytes in sorted((bundled_files or {}).items()):
        marker = _read_csv_schema_marker(raw_bytes)
        if marker == "ies.device-data":
            _validate_device_data_csv(raw_bytes, label=rel_path)
        elif marker == "ies.price-series":
            res, _u, count = _validate_price_series_csv(raw_bytes, label=rel_path)
            day = _DAY_POINTS[res]
            if count not in (day, day * 7, day * 365):
                raise GatewayValidationError(f"{rel_path}: seed price length {count} not in repeat cycle")
        else:
            raise GatewayValidationError(
                f"{rel_path}: unrecognized CSV schema (expected ies.device-data or ies.price-series)"
            )


def validate_device_model_mapping(
    data: Any,
    *,
    allow_user_namespace: bool = False,
    bundled_files: Mapping[str, bytes] | None = None,
) -> dict[str, Any]:
    """Validate structural JSON Schema, required `category`, and bundled CSV rules of a device model."""
    if not isinstance(data, Mapping):
        raise GatewayValidationError("Device model must be a YAML mapping")
    doc = dict(data)
    check_finite_json(doc, "device_model")
    if "inputs" in doc:
        raise GatewayValidationError("Template 'inputs' are not allowed in published market device models")

    validator = Draft202012Validator(load_contract_schema("device-model-1.0.0.schema.json"))
    errors = sorted(validator.iter_errors(doc), key=lambda exc: list(exc.absolute_path))
    if errors:
        first = errors[0]
        loc = "/".join(str(p) for p in first.absolute_path) or "<root>"
        raise GatewayValidationError(f"Device model invalid [{loc}]: {first.message}")

    parse_artifact_id(
        doc["device"]["id"],
        kind="device_model",
        allow_user_namespace=allow_user_namespace,
    )
    _validate_device_bundled_refs(doc, bundled_files=bundled_files)
    return doc


def validate_device_zip_preflight(
    zip_path: Path,
    *,
    allow_user_namespace: bool = False,
) -> GatewayDevicePackage:
    """Read-only preflight validation of a submitted `*.device.zip` archive."""
    try:
        zf = zipfile.ZipFile(zip_path, "r")
    except (OSError, zipfile.BadZipFile) as exc:
        raise GatewayValidationError(f"Invalid device ZIP archive: {exc}") from exc

    entries: dict[str, bytes] = {}
    with zf:
        infos = [info for info in zf.infolist() if not info.is_dir()]
        if len(infos) > _MAX_ZIP_ENTRIES:
            raise GatewayValidationError(f"Device ZIP exceeds max entry count ({_MAX_ZIP_ENTRIES})")
        for info in infos:
            mode = (info.external_attr >> 16) & 0o170000
            if mode == stat.S_IFLNK:
                raise GatewayValidationError(f"Symlink forbidden in device ZIP: {info.filename!r}")
            clean_rel = _check_archive_entry_name(info.filename)
            if clean_rel in entries:
                raise GatewayValidationError(f"Duplicate entry in device ZIP: {clean_rel!r}")
            entries[clean_rel] = zf.read(info.filename)

    device_yamls = [name for name in entries if "/" not in name and name.endswith(".device.yaml")]
    if len(device_yamls) != 1:
        raise GatewayValidationError(
            f"Device package must place exactly 1 <id>.device.yaml directly at root (got {device_yamls!r})"
        )
    yaml_filename = device_yamls[0]
    yaml_bytes = entries[yaml_filename]
    try:
        yaml_text = yaml_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise GatewayValidationError(f"{yaml_filename} must be valid UTF-8: {exc}") from exc

    docs: dict[str, bytes] = {}
    assets: dict[str, bytes] = {}
    bundled_data: dict[str, bytes] = {}
    meta_raw: dict[str, Any] | None = None

    for rel_path, content in sorted(entries.items()):
        if rel_path == yaml_filename:
            continue
        if rel_path == "meta.yaml":
            try:
                loaded_meta = load_safe_yaml(content.decode("utf-8"))
            except UnicodeDecodeError as exc:
                raise GatewayValidationError(f"meta.yaml must be valid UTF-8: {exc}") from exc
            if not isinstance(loaded_meta, Mapping):
                raise GatewayValidationError("meta.yaml must be a YAML mapping")
            meta_raw = dict(loaded_meta)
        elif rel_path in _DEVICE_DOC_NAMES:
            try:
                content.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise GatewayValidationError(f"{rel_path} must be valid UTF-8: {exc}") from exc
            if len(content) > _MAX_DOC_BYTES:
                raise GatewayValidationError(f"{rel_path} exceeds {_MAX_DOC_BYTES} bytes limit")
            docs[rel_path] = content
        elif rel_path.startswith("data/") and rel_path.endswith(".csv"):
            bundled_data[rel_path] = content
        elif rel_path.startswith("assets/"):
            ext = PurePosixPath(rel_path).suffix.lower()
            if ext not in _MEDIA_EXTS:
                raise GatewayValidationError(f"Unsupported media extension under assets/: {rel_path!r}")
            if not content or len(content) > _MAX_MEDIA_FILE_BYTES:
                raise GatewayValidationError(f"Media file {rel_path!r} size out of bounds")
            if ext == ".svg":
                _validate_safe_svg(content, label=rel_path)
            assets[rel_path] = content
        else:
            raise GatewayValidationError(f"Unauthorized entry in device ZIP: {rel_path!r}")

    if len(assets) > _MAX_MEDIA_FILES:
        raise GatewayValidationError(f"Too many media files under assets/: > {_MAX_MEDIA_FILES}")

    raw_doc = load_safe_yaml(yaml_text)
    device_doc = validate_device_model_mapping(
        raw_doc,
        allow_user_namespace=allow_user_namespace,
        bundled_files=bundled_data,
    )
    artifact_id = str(device_doc["device"]["id"])
    expected_yaml = f"{artifact_id}.device.yaml"
    if yaml_filename != expected_yaml:
        raise GatewayValidationError(
            f"Root YAML {yaml_filename!r} does not match device.id {artifact_id!r}"
        )

    if meta_raw is not None:
        if meta_raw.get("schema") != "ies.market-artifact-meta" or meta_raw.get("schema_version") != "1.0.0":
            raise GatewayValidationError("meta.yaml must declare ies.market-artifact-meta@1.0.0")
        if meta_raw.get("id") != artifact_id:
            raise GatewayValidationError(
                f"meta.yaml id {meta_raw.get('id')!r} does not match device.id {artifact_id!r}"
            )
        if meta_raw.get("kind") != "device_model":
            raise GatewayValidationError(
                f"meta.yaml kind must be 'device_model', got {meta_raw.get('kind')!r}"
            )
        rev = meta_raw.get("revision")
        if isinstance(rev, bool) or not isinstance(rev, int) or rev < 1:
            raise GatewayValidationError(f"meta.yaml revision must be integer >= 1, got {rev!r}")
        if "compatibility" in meta_raw:
            validate_pies_compatibility_map(meta_raw["compatibility"], label="meta.yaml compatibility")

    return GatewayDevicePackage(
        artifact_id=artifact_id,
        yaml_filename=yaml_filename,
        yaml_bytes=yaml_bytes,
        device_doc=device_doc,
        meta_raw=meta_raw,
        docs=MappingProxyType(docs),
        assets=MappingProxyType(assets),
        bundled_data=MappingProxyType(bundled_data),
    )


def _check_archive_entry_name(rel_posix: str) -> str:
    if (
        not rel_posix
        or rel_posix.startswith("/")
        or "\\" in rel_posix
        or _DRIVE_PREFIX_RE.match(rel_posix)
    ):
        raise GatewayValidationError(f"Unsafe path in plugin package: {rel_posix!r}")
    raw_parts = rel_posix.split("/")
    if "" in raw_parts or ".." in raw_parts:
        raise GatewayValidationError(f"Unsafe path in plugin package: {rel_posix!r}")
    parts = [part for part in raw_parts if part != "."]
    if not parts:
        raise GatewayValidationError(f"Empty path segment in plugin package: {rel_posix!r}")
    if parts[-1].lower() in _FORBIDDEN_FILENAMES:
        raise GatewayValidationError(f"Forbidden build file in plugin package: {rel_posix!r}")
    return "/".join(parts)


def validate_plugin_zip_preflight(zip_path: Path) -> tuple[GatewayPluginManifest, bytes | None]:
    """Read-only preflight validation of a submitted `*.algorithm.zip` archive without code execution."""
    try:
        zf = zipfile.ZipFile(zip_path, "r")
    except (OSError, zipfile.BadZipFile) as exc:
        raise GatewayValidationError(f"Invalid plugin ZIP archive: {exc}") from exc

    with zf:
        file_entries: set[str] = set()
        dir_prefixes: set[str] = set()
        for info in zf.infolist():
            if info.is_dir() and info.filename.rstrip("/") in {"", "."}:
                continue
            clean_rel = _check_archive_entry_name(info.filename.rstrip("/"))
            if info.is_dir():
                dir_prefixes.add(clean_rel)
            else:
                file_entries.add(clean_rel)
                parts = clean_rel.split("/")
                for depth in range(1, len(parts)):
                    dir_prefixes.add("/".join(parts[:depth]))

        if "plugin.yaml" not in file_entries:
            raise GatewayValidationError(
                "Plugin package must place plugin.yaml directly at root (no wrapper directory)"
            )

        try:
            manifest_text = zf.read("plugin.yaml").decode("utf-8")
        except UnicodeDecodeError as exc:
            raise GatewayValidationError(f"plugin.yaml must be valid UTF-8: {exc}") from exc

        raw_manifest = load_safe_yaml(manifest_text)
        if not isinstance(raw_manifest, Mapping):
            raise GatewayValidationError("Plugin manifest root must be a YAML mapping")
        data = dict(raw_manifest)
        if data.get("schema") != PLUGIN_SCHEMA:
            raise GatewayValidationError(
                f"Unsupported plugin schema {data.get('schema')!r}; expected {PLUGIN_SCHEMA!r}"
            )
        if data.get("schema_version") != PLUGIN_SCHEMA_VERSION:
            raise GatewayValidationError(
                f"Unsupported plugin schema_version {data.get('schema_version')!r}; "
                f"expected {PLUGIN_SCHEMA_VERSION!r}"
            )

        validator = Draft202012Validator(load_contract_schema("plugin-1.0.0.schema.json"))
        errors = sorted(validator.iter_errors(data), key=lambda e: list(e.absolute_path))
        if errors:
            first = errors[0]
            loc = "/".join(str(p) for p in first.absolute_path) or "<root>"
            raise GatewayValidationError(f"Plugin manifest invalid [{loc}]: {first.message}")

        compat = validate_pies_compatibility_map(data["compatibility"], label="compatibility")

        params_schema = data["parameters_schema"]
        try:
            Draft202012Validator.check_schema(params_schema)
        except SchemaError as exc:
            raise GatewayValidationError(
                f"Invalid Draft 2020-12 parameters_schema: {exc.message}"
            ) from exc
        if not isinstance(params_schema, Mapping) or params_schema.get("type") != "object":
            raise GatewayValidationError("parameters_schema root must declare type: 'object'")

        res_def = data["resources"]["default"]
        res_max = data["resources"]["maximum"]
        for field_name in ("cpu", "memory_mb", "timeout_seconds", "process_limit"):
            if res_def[field_name] > res_max[field_name]:
                raise GatewayValidationError(
                    f"resources.default.{field_name} exceeds resources.maximum.{field_name}"
                )

        if "iteration" in data and data["iteration"].get("enabled"):
            raw_iter = data["iteration"]
            if "max_iterations_default" not in raw_iter or "convergence_metric" not in raw_iter:
                raise GatewayValidationError(
                    "iteration.max_iterations_default and convergence_metric are required when enabled"
                )

        plugin_id = str(data["plugin_id"])
        kind = str(data["kind"])
        parse_artifact_id(plugin_id, kind=kind, allow_user_namespace=False)

        req_rel = data["runtime"].get("requirements")
        if req_rel is not None:
            clean_req = check_relative_path(req_rel, "runtime.requirements")
            if clean_req not in file_entries:
                raise GatewayValidationError(
                    f"Declared runtime.requirements file does not exist: {clean_req!r}"
                )
            try:
                zf.read(clean_req).decode("utf-8")
            except UnicodeDecodeError as exc:
                raise GatewayValidationError(
                    f"Declared runtime.requirements is unreadable UTF-8: {exc}"
                ) from exc

        lic = data.get("license")
        if not isinstance(lic, str) or not lic.strip():
            raise GatewayValidationError("Market validation requires 'license' field in plugin.yaml")

        readme_bytes: bytes | None = None
        for required_doc in ("README.md", "LICENSE"):
            if required_doc not in file_entries:
                raise GatewayValidationError(
                    f"Market validation requires non-empty {required_doc!r} at package root"
                )
            raw_doc = zf.read(required_doc)
            try:
                decoded = raw_doc.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise GatewayValidationError(f"{required_doc} must be valid UTF-8: {exc}") from exc
            if not decoded.strip():
                raise GatewayValidationError(
                    f"Market validation requires non-empty {required_doc!r} at package root"
                )
            if required_doc == "README.md":
                readme_bytes = raw_doc

        raw_tests = data.get("tests") or ()
        if not raw_tests:
            raise GatewayValidationError("Market validation requires at least one entry in 'tests'")
        seen_ids: set[str] = set()
        for item in raw_tests:
            test_id = str(item["id"])
            if test_id in seen_ids:
                raise GatewayValidationError(f"Duplicate plugin test id: {test_id!r}")
            seen_ids.add(test_id)
            if "in" in item:
                in_rel = check_relative_path(item["in"], f"tests[{test_id!r}].in")
                exp_rel = check_relative_path(item["expected"], f"tests[{test_id!r}].expected")
                if in_rel not in dir_prefixes or exp_rel not in dir_prefixes:
                    raise GatewayValidationError(
                        f"Directory test {test_id!r} missing in/ or expected/ directory"
                    )
            else:
                in_rel = check_relative_path(item["input"], f"tests[{test_id!r}].input")
                exp_rel = check_relative_path(item["expected"], f"tests[{test_id!r}].expected")
                if in_rel not in file_entries or exp_rel not in file_entries:
                    raise GatewayValidationError(
                        f"File test {test_id!r} missing input or expected file"
                    )

        manifest = GatewayPluginManifest(
            plugin_id=plugin_id,
            version=str(data["version"]),
            kind=kind,
            name={str(k): str(v) for k, v in dict(data["name"]).items()},
            description=str(data["description"]),
            license=lic.strip(),
            compatibility=compat,
            consumes=tuple(str(x) for x in data.get("consumes", ())),
            produces=tuple(str(x) for x in data.get("produces", ())),
        )
        return manifest, readme_bytes


def validate_publishers_registry(data: Any) -> dict[str, Any]:
    """Validate an `ies.publishers@1.0.0` mapping."""
    if not isinstance(data, Mapping):
        raise GatewayValidationError("Publishers registry must be a mapping")
    doc = dict(data)
    check_finite_json(doc, "publishers")

    validator = Draft202012Validator(load_contract_schema("publishers-1.0.0.schema.json"))
    errors = sorted(validator.iter_errors(doc), key=lambda e: list(e.absolute_path))
    if errors:
        first = errors[0]
        loc = "/".join(str(p) for p in first.absolute_path) or "<root>"
        raise GatewayValidationError(f"Publishers registry invalid [{loc}]: {first.message}")

    for pub, reg in doc["publishers"].items():
        if pub in FORBIDDEN_REGISTRY_PUBLISHERS:
            raise GatewayValidationError(f"Reserved publisher prefix {pub!r} cannot be registered")
        if not isinstance(reg, Mapping):
            raise GatewayValidationError(f"Publisher entry {pub!r} must be a mapping")
        raw_email = reg.get("email")
        if pub == "ies":
            if raw_email is not None:
                norm = normalize_email(str(raw_email))
                if raw_email != norm:
                    raise GatewayValidationError(
                        f"Publisher {pub!r} email must be normalized lowercase: {raw_email!r}"
                    )
        else:
            if not isinstance(raw_email, str) or not raw_email:
                raise GatewayValidationError(f"Publisher {pub!r} must declare a non-empty email")
            norm = normalize_email(raw_email)
            if raw_email != norm:
                raise GatewayValidationError(
                    f"Publisher {pub!r} email must be normalized lowercase: {raw_email!r}"
                )
            pub_status = reg.get("status")
            if pub_status not in ("active", "suspended"):
                raise GatewayValidationError(
                    f"Publisher {pub!r} must declare explicit status 'active' or 'suspended' "
                    f"(got {pub_status!r})"
                )
    return doc


def validate_market_submission(data: Any) -> dict[str, Any]:
    """Validate an `ies.market-submission@1.0.0` payload with normalized public maintainer email."""
    if not isinstance(data, Mapping):
        raise GatewayValidationError("Market submission must be a JSON object")
    doc = dict(data)
    check_finite_json(doc, "market_submission")

    validator = Draft202012Validator(load_contract_schema("market-submission-1.0.0.schema.json"))
    errors = sorted(validator.iter_errors(doc), key=lambda e: list(e.absolute_path))
    if errors:
        first = errors[0]
        loc = "/".join(str(p) for p in first.absolute_path) or "<root>"
        raise GatewayValidationError(f"Market submission invalid [{loc}]: {first.message}")

    norm_email = normalize_email(str(doc["maintainer_email"]))
    if doc["maintainer_email"] != norm_email:
        raise GatewayValidationError("Submission maintainer_email must be normalized lowercase")

    parsed = parse_artifact_id(doc["artifact_id"], kind=doc["kind"], allow_user_namespace=False)
    if doc["publisher"] != parsed.publisher:
        raise GatewayValidationError(
            f"Submission publisher {doc['publisher']!r} does not match artifact_id {doc['artifact_id']!r}"
        )
    filename = check_relative_path(doc["package_filename"], "package_filename")
    if "/" in filename:
        raise GatewayValidationError("package_filename must be a basename without directory separators")
    expected_ext = ".device.zip" if doc["kind"] == "device_model" else ".algorithm.zip"
    if not filename.endswith(expected_ext):
        raise GatewayValidationError(
            f"package_filename {filename!r} must end with {expected_ext!r} for kind {doc['kind']!r}"
        )
    return doc


_JSON_FENCE_RE = re.compile(r"```json\s*\n(.*?)\n```", re.DOTALL)


def extract_submission_metadata_from_pr_body(body: str | None) -> dict[str, Any] | None:
    """Extract and validate an `ies.market-submission@1.0.0` JSON block from a PR body."""
    if not isinstance(body, str) or not body.strip():
        return None
    for match in _JSON_FENCE_RE.finditer(body):
        raw_block = match.group(1).strip()
        try:
            parsed = json.loads(raw_block)
        except ValueError:
            continue
        if (
            not isinstance(parsed, Mapping)
            or parsed.get("schema") != MARKET_SUBMISSION_SCHEMA
            or parsed.get("schema_version") != MARKET_SUBMISSION_VERSION
        ):
            continue
        try:
            return validate_market_submission(parsed)
        except GatewayValidationError:
            continue
    return None


def submission_version_label(submission: Mapping[str, Any]) -> str:
    """Return canonical version directory label (`r<N>` for device_model, `<semver>` for plugins)."""
    if submission.get("kind") == "device_model":
        return f"r{submission['revision']}"
    return str(submission["version"])
