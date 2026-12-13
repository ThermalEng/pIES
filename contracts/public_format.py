"""Single-source public format rules shared by pIES Backend, Market Gateway, and pIES-Market.

Zero business or domain dependencies: uses only Python standard library and PyYAML.
Maintained authoritatively in ``ThermalEng/pIES/contracts/public_format.py`` and
synced one-way to ``ThermalEng/pIES-Market/contracts/public_format.py``.

Scope (Public Format Layer):
- Strict YAML 1.2 Core SafeLoader (forbids anchors, aliases, merge keys, duplicate
  keys, and multi-document streams; preserves YAML 1.2 plain scalar line folding,
  YAML 1.2 booleans, and YAML 1.2 decimal/0o/0x integer parsing).
- Recursive finite-number JSON/YAML guard (rejects NaN / Inf / -Inf).
- Safe relative POSIX path and ZIP archive entry name validation (ZipSlip guard).
- Strict SemVer (``MAJOR.MINOR.PATCH``) parser.
- Safe UTF-8 ``<svg>`` sanitizer (forbids DOCTYPE/ENTITY, scripts, event handlers,
  ``<foreignObject>``, and ``javascript:`` / ``data:text/html`` URIs).
- Email normalization and submission version-label helpers.
"""

from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from pathlib import PurePosixPath
from typing import Any

import yaml

__all__ = [
    "PublicFormatError",
    "SafeYamlError",
    "StrictYaml12SafeLoader",
    "check_archive_entry_name",
    "check_finite_json",
    "check_relative_path",
    "load_safe_yaml",
    "normalize_email",
    "parse_semver",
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
_EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
_SVG_PRE_PARSE_RE = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_SVG_UNSAFE_URI_RE = re.compile(r"(?:javascript:|data\s*:\s*text/html)", re.IGNORECASE)
_SVG_FORBIDDEN_TAGS = frozenset({"script", "foreignobject"})


class PublicFormatError(ValueError):
    """Base error raised when public format contract rules are violated."""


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
