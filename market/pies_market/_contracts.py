"""Self-contained market schema validation and deterministic packaging helpers.

Reads single-source public JSON Schemas directly from `contracts/schemas/`.
Zero `pies_sdk` and zero `backend` dependencies.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import Any

import yaml
from jsonschema import Draft202012Validator

CURRENT_PIES_VERSION = "1.9.0"
MARKET_INDEX_SCHEMA = "ies.market-index"
MARKET_INDEX_VERSION = "1.0.0"
MARKET_SUBMISSION_SCHEMA = "ies.market-submission"
MARKET_SUBMISSION_VERSION = "1.0.0"
_JSON_FENCE_RE = re.compile(r"```json\s*\n(.*?)\n```", re.DOTALL)

PLUGIN_KINDS: tuple[str, ...] = ("predictor", "generator", "solver", "evaluator", "algorithm")
_FORBIDDEN_FILES = frozenset({"Dockerfile", ".dockerignore"})
_COPY_IGNORE_DIRS = frozenset({"__pycache__", ".git", ".pytest_cache"})
_COPY_IGNORE_SUFFIXES = frozenset({".pyc", ".pyo"})

MAX_DOC_BYTES = 256 * 1024
MAX_MEDIA_FILES = 10
MAX_DEVICE_PACKAGE_ENTRIES = 200
MAX_DEVICE_PACKAGE_BYTES = 64 * 1024 * 1024
MAX_MEDIA_FILE_BYTES = 1024 * 1024
MEDIA_EXT_TO_TYPE: dict[str, str] = {
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}
OPTIONAL_DOC_FILENAMES: dict[str, str] = {
    "readme_en": "README.md",
    "readme_zh": "README.zh-CN.md",
    "changelog_en": "CHANGELOG.md",
    "changelog_zh": "CHANGELOG.zh-CN.md",
}
_SVG_PRE_PARSE_RE = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_SVG_UNSAFE_URI_RE = re.compile(r"(?:javascript:|data\s*:\s*text/html)", re.IGNORECASE)
_SVG_FORBIDDEN_TAGS = frozenset({"script", "foreignobject"})

_SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
_CLAUSE_RE = re.compile(r"^(>=|<=|>|<|==|!=)?\s*(\d+\.\d+\.\d+)$")
_SLUG_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_PUB_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,31}$")
_EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
FORBIDDEN_REGISTRY_PUBLISHERS = frozenset({"user", "admin", "system", "official"})

_FIXED_ZIP_TIME = (2020, 1, 1, 0, 0, 0)


class MarketError(ValueError):
    """Base error for pIES market validation, packaging, and export."""


class SafeYamlError(MarketError):
    """Raised on invalid or unsafe YAML input."""


_YAML12_BOOL_RE = re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$")
_YAML12_INT_RE = re.compile(r"^(?:[-+]?[0-9]+|0o[0-7]+|0x[0-9a-fA-F]+)$")
_YAML12_FLOAT_RE = re.compile(
    r"^(?:[-+]?(?:\.[0-9]+(?:[eE][-+]?[0-9]+)?|[0-9]+\.[0-9]*(?:[eE][-+]?[0-9]+)?|"
    r"[0-9]+[eE][-+]?[0-9]+)|[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN))$"
)
_YAML12_NULL_RE = re.compile(r"^(?:~|null|Null|NULL|)$")


class _StrictSafeLoader(yaml.SafeLoader):
    """YAML 1.2 Core SafeLoader forbidding anchors, aliases, merge keys, and duplicate keys."""

    def compose_node(self, parent: yaml.Node | None, index: Any) -> yaml.Node:
        event = self.peek_event()
        if isinstance(event, yaml.AliasEvent):
            raise SafeYamlError("YAML aliases are forbidden")
        if getattr(event, "anchor", None) is not None:
            raise SafeYamlError("YAML anchors are forbidden")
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
        if key_node.tag == "tag:yaml.org,2002:merge" or (
            isinstance(key_node, yaml.ScalarNode) and key_node.value == "<<"
        ):
            raise SafeYamlError("YAML merge key '<<' is forbidden")
        key = loader.construct_object(key_node, deep=deep)
        if key in mapping:
            raise SafeYamlError(f"Duplicate YAML mapping key: {key!r}")
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_StrictSafeLoader.yaml_implicit_resolvers = {}
for _first_char in ("~", "n", "N", ""):
    _StrictSafeLoader.add_implicit_resolver("tag:yaml.org,2002:null", _YAML12_NULL_RE, [_first_char])
for _first_char in ("t", "T", "f", "F"):
    _StrictSafeLoader.add_implicit_resolver("tag:yaml.org,2002:bool", _YAML12_BOOL_RE, [_first_char])
for _first_char in ("-", "+", "0", "1", "2", "3", "4", "5", "6", "7", "8", "9"):
    _StrictSafeLoader.add_implicit_resolver("tag:yaml.org,2002:int", _YAML12_INT_RE, [_first_char])
for _first_char in ("-", "+", ".", "0", "1", "2", "3", "4", "5", "6", "7", "8", "9"):
    _StrictSafeLoader.add_implicit_resolver("tag:yaml.org,2002:float", _YAML12_FLOAT_RE, [_first_char])

_StrictSafeLoader.add_constructor("tag:yaml.org,2002:int", _StrictSafeLoader.construct_yaml12_int)
_StrictSafeLoader.add_constructor("tag:yaml.org,2002:float", _StrictSafeLoader.construct_yaml12_float)
_StrictSafeLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_mapping_no_dups,
)


def load_safe_yaml(text: str) -> Any:
    try:
        return yaml.load(text, Loader=_StrictSafeLoader)
    except SafeYamlError:
        raise
    except yaml.YAMLError as exc:
        raise SafeYamlError(str(exc)) from exc


def check_finite_json(value: Any, label: str = "value") -> None:
    if isinstance(value, bool) or value is None or isinstance(value, (str, int)):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise MarketError(f"{label} contains non-finite float: {value!r}")
        return
    if isinstance(value, Mapping):
        for k, v in value.items():
            check_finite_json(v, f"{label}.{k}")
        return
    if isinstance(value, (list, tuple)):
        for idx, item in enumerate(value):
            check_finite_json(item, f"{label}[{idx}]")
        return


def _reject_json_constant(token: str) -> Any:
    raise MarketError(f"Non-finite JSON constant not allowed: {token!r}")


def read_json_file(path: str | Path) -> Any:
    target = Path(path)
    try:
        data = json.loads(
            target.read_text(encoding="utf-8"),
            parse_constant=_reject_json_constant,
        )
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise MarketError(f"Failed to read JSON file {target}: {exc}") from exc
    check_finite_json(data, target.name)
    return data


def write_json_file(path: str | Path, payload: Any) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n"
    target.write_text(text, encoding="utf-8")
    return target


def check_relative_path(raw: object, field_name: str) -> str:
    if not isinstance(raw, str) or not raw.strip() or "\\" in raw:
        raise MarketError(f"{field_name} must be a safe relative POSIX path: {raw!r}")
    p = PurePosixPath(raw)
    if p.is_absolute() or any(part in ("", ".", "..") for part in p.parts):
        raise MarketError(f"{field_name} must not escape root: {raw!r}")
    return p.as_posix()


def validate_safe_svg(raw_bytes: bytes, *, label: str = "svg") -> None:
    """Validate UTF-8 well-formed `<svg>` without scripts, event handlers, entities, or HTML."""
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise MarketError(f"{label} must be valid UTF-8: {exc}") from exc
    if _SVG_PRE_PARSE_RE.search(text):
        raise MarketError(f"{label} contains forbidden active/scriptable SVG content")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise MarketError(f"{label} is not valid XML: {exc}") from exc
    tag = root.tag.rsplit("}", 1)[-1].lower()
    if tag != "svg":
        raise MarketError(f"{label} root element must be <svg>, got {tag!r}")
    for elem in root.iter():
        local_tag = elem.tag.rsplit("}", 1)[-1].lower()
        if local_tag in _SVG_FORBIDDEN_TAGS:
            raise MarketError(f"{label} contains forbidden active/scriptable SVG content: <{local_tag}>")
        for attr_name, attr_val in elem.attrib.items():
            local_attr = attr_name.rsplit("}", 1)[-1].lower()
            if local_attr.startswith("on"):
                raise MarketError(f"{label} contains forbidden active/scriptable SVG content: {local_attr}")
            cleaned_val = re.sub(r"[\s\x00-\x1f]+", "", attr_val)
            if _SVG_UNSAFE_URI_RE.search(cleaned_val):
                raise MarketError(f"{label} contains forbidden active/scriptable SVG content")


def validate_doc_bytes(raw_bytes: bytes, *, label: str) -> str:
    if len(raw_bytes) > MAX_DOC_BYTES:
        raise MarketError(f"{label} exceeds {MAX_DOC_BYTES} bytes limit")
    try:
        return raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise MarketError(f"{label} must be valid UTF-8: {exc}") from exc


def validate_media_entry(rel_path: str, raw_bytes: bytes) -> tuple[str, str]:
    norm = check_relative_path(rel_path, "media_path")
    if not norm.startswith("assets/"):
        raise MarketError(f"Media file must live under assets/: {norm!r}")
    sub_rel = norm[len("assets/") :]
    ext = PurePosixPath(norm).suffix.lower()
    media_type = MEDIA_EXT_TO_TYPE.get(ext)
    if media_type is None:
        raise MarketError(f"Unsupported media extension under assets/: {norm!r}")
    if len(raw_bytes) == 0 or len(raw_bytes) > MAX_MEDIA_FILE_BYTES:
        raise MarketError(f"Media file {norm!r} size must be 1..{MAX_MEDIA_FILE_BYTES} bytes")
    if media_type == "image/svg+xml":
        validate_safe_svg(raw_bytes, label=norm)
    return sub_rel, media_type


def default_media_caption(sub_rel: str) -> dict[str, str]:
    stem = PurePosixPath(sub_rel).stem.lower()
    if stem == "overview":
        return {"zh_cn": "结构与原理示意图", "en_us": "Overview Diagram"}
    readable = PurePosixPath(sub_rel).stem.replace("_", " ").replace("-", " ").strip() or sub_rel
    return {"zh_cn": f"配图：{readable}", "en_us": f"Illustration: {readable}"}


def collect_dir_docs_and_media(
    primary_dir: Path,
    *,
    fallback_dir: Path | None = None,
) -> tuple[dict[str, Path], tuple[tuple[str, Path, str], ...]]:
    """Discover and validate optional localized docs and `assets/*` images under a directory."""
    docs: dict[str, Path] = {}
    search_dirs = [primary_dir]
    if fallback_dir is not None and fallback_dir != primary_dir:
        search_dirs.append(fallback_dir)
    for key, filename in OPTIONAL_DOC_FILENAMES.items():
        for base in search_dirs:
            cand = base / filename
            if cand.is_file():
                if cand.is_symlink():
                    raise MarketError(f"Symlink forbidden for doc file: {cand}")
                validate_doc_bytes(cand.read_bytes(), label=filename)
                docs[key] = cand
                break

    media: list[tuple[str, Path, str]] = []
    seen_sub: set[str] = set()
    for base in search_dirs:
        assets_dir = base / "assets"
        if not assets_dir.exists():
            continue
        if assets_dir.is_symlink() or not assets_dir.is_dir():
            raise MarketError(f"assets must be a regular directory: {assets_dir}")
        for fp in sorted(assets_dir.rglob("*")):
            if fp.is_symlink():
                raise MarketError(f"Symlink forbidden under assets/: {fp}")
            if fp.is_dir():
                continue
            rel = f"assets/{fp.relative_to(assets_dir).as_posix()}"
            sub_rel, media_type = validate_media_entry(rel, fp.read_bytes())
            if sub_rel not in seen_sub:
                seen_sub.add(sub_rel)
                media.append((sub_rel, fp, media_type))
    if len(media) > MAX_MEDIA_FILES:
        raise MarketError(f"Too many media files under assets/: {len(media)} > {MAX_MEDIA_FILES}")
    return docs, tuple(media)


def parse_semver(version: object) -> tuple[int, int, int]:
    if not isinstance(version, str):
        raise MarketError(f"Invalid semver: {version!r}")
    match = _SEMVER_RE.fullmatch(version.strip())
    if not match:
        raise MarketError(f"Invalid semver: {version!r}")
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def validate_version_constraint_syntax(
    constraint: str, *, target_name: str = "pies"
) -> tuple[tuple[str, tuple[int, int, int]], ...]:
    """Validate semver constraint syntax without pinning to a single runtime version."""
    if not isinstance(constraint, str) or not constraint.strip():
        raise MarketError(f"compatibility.{target_name} constraint must be non-empty")
    clauses: list[tuple[str, tuple[int, int, int]]] = []
    for clause in (part.strip() for part in constraint.split(",")):
        match = _CLAUSE_RE.fullmatch(clause)
        if not match:
            raise MarketError(f"Invalid compatibility.{target_name} clause: {clause!r}")
        op = match.group(1) or "=="
        expected = parse_semver(match.group(2))
        clauses.append((op, expected))
    return tuple(clauses)


def check_version_constraint(actual_version: str, constraint: str, *, target_name: str) -> None:
    actual = parse_semver(actual_version)
    for op, expected in validate_version_constraint_syntax(constraint, target_name=target_name):
        ok = (
            (op == "==" and actual == expected)
            or (op == "!=" and actual != expected)
            or (op == ">=" and actual >= expected)
            or (op == "<=" and actual <= expected)
            or (op == ">" and actual > expected)
            or (op == "<" and actual < expected)
        )
        if not ok:
            raise MarketError(
                f"Incompatible {target_name} version {actual_version!r}: requires {constraint!r}"
            )


@dataclass(frozen=True, slots=True)
class ParsedArtifactId:
    raw: str
    scope: str
    publisher: str
    kind: str | None
    slug: str


def parse_artifact_id(
    artifact_id: object,
    *,
    kind: str,
    allow_user_namespace: bool = False,
) -> ParsedArtifactId:
    if not isinstance(artifact_id, str) or not artifact_id.strip():
        raise MarketError(f"Artifact id must be a non-empty string: {artifact_id!r}")
    expected_type = "device" if kind == "device_model" else kind
    if kind != "device_model" and kind not in PLUGIN_KINDS:
        raise MarketError(f"Unsupported plugin kind: {kind!r}")

    parts = artifact_id.split(".")
    if len(parts) == 4 and parts[0] == "user":
        if not allow_user_namespace:
            raise MarketError(f"Local user namespace id {artifact_id!r} is forbidden in public market")
        _, pub_ns, art_type, slug = parts
        if not re.fullmatch(r"^[0-9a-hjkmnp-tv-z]{12}$", pub_ns):
            raise MarketError(f"Invalid user public_namespace in id {artifact_id!r}")
        scope = "user"
        publisher = f"user.{pub_ns}"
    elif len(parts) == 3:
        prefix, art_type, slug = parts
        if not _PUB_RE.fullmatch(prefix) and prefix != "ies":
            raise MarketError(f"Invalid publisher prefix in id {artifact_id!r}: {prefix!r}")
        if prefix == "ies":
            scope = "official"
        elif prefix in {"user", "admin", "system", "official"}:
            raise MarketError(f"Publisher prefix {prefix!r} in id {artifact_id!r} is reserved")
        else:
            scope = "publisher"
        publisher = prefix
    else:
        raise MarketError(f"Invalid {kind} artifact id: {artifact_id!r}")

    if art_type != expected_type or not _SLUG_RE.fullmatch(slug):
        raise MarketError(f"Invalid {kind} artifact id: {artifact_id!r}")

    return ParsedArtifactId(
        raw=artifact_id,
        scope=scope,
        publisher=publisher,
        kind=None if kind == "device_model" else kind,
        slug=slug,
    )


def contracts_schemas_dir() -> Path:
    env_dir = os.environ.get("PIES_CONTRACTS_SCHEMA_DIR")
    if env_dir:
        candidate = Path(env_dir)
        if candidate.is_dir():
            return candidate
    here = Path(__file__).resolve()
    for parent in here.parents:
        candidate = parent / "contracts" / "schemas"
        if candidate.is_dir():
            return candidate
    for fallback in (Path("/app/contracts/schemas"), Path("/tmp/contracts/schemas")):
        if fallback.is_dir():
            return fallback
    raise MarketError("Could not locate single-source contracts/schemas/ directory")


@lru_cache(maxsize=32)
def load_contract_schema(filename: str) -> dict[str, Any]:
    path = contracts_schemas_dir() / filename
    if not path.is_file():
        raise MarketError(f"Missing contract schema file: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def _validate_against_schema(data: Mapping[str, Any], schema_filename: str, label: str) -> None:
    validator = Draft202012Validator(load_contract_schema(schema_filename))
    errors = sorted(validator.iter_errors(dict(data)), key=lambda e: list(e.absolute_path))
    if errors:
        first = errors[0]
        loc = "/".join(str(p) for p in first.absolute_path) or "<root>"
        raise MarketError(f"{label} invalid [{loc}]: {first.message}")


def normalize_email(email: object) -> str:
    if not isinstance(email, str):
        raise MarketError("Email must be a string")
    cleaned = email.strip().lower()
    if not cleaned or not _EMAIL_RE.fullmatch(cleaned):
        raise MarketError(f"Invalid email address: {email!r}")
    return cleaned


def validate_publishers_registry(pub_data: Mapping[str, Any]) -> dict[str, Any]:
    _validate_against_schema(pub_data, "publishers-1.0.0.schema.json", "publishers.yaml")
    publishers = pub_data.get("publishers") or {}
    for pub, reg in publishers.items():
        if pub in FORBIDDEN_REGISTRY_PUBLISHERS:
            raise MarketError(f"Reserved publisher cannot be registered: {pub!r}")
        if not isinstance(reg, Mapping):
            raise MarketError(f"Publisher entry {pub!r} must be a mapping")
        raw_email = reg.get("email")
        if pub == "ies":
            if raw_email is not None:
                norm = normalize_email(raw_email)
                if raw_email != norm:
                    raise MarketError(
                        f"Publisher {pub!r} email must be normalized lowercase: {raw_email!r}"
                    )
        else:
            if not isinstance(raw_email, str) or not raw_email:
                raise MarketError(f"Publisher {pub!r} must declare a non-empty public email")
            norm = normalize_email(raw_email)
            if raw_email != norm:
                raise MarketError(
                    f"Publisher {pub!r} email must be normalized lowercase: {raw_email!r}"
                )
            status = reg.get("status")
            if status not in ("active", "suspended"):
                raise MarketError(
                    f"Publisher {pub!r} must declare explicit status 'active' or 'suspended' "
                    f"(got {status!r})"
                )
    return dict(pub_data)


def validate_market_submission(data: Mapping[str, Any]) -> dict[str, Any]:
    """Validate an `ies.market-submission@1.0.0` metadata payload."""
    if not isinstance(data, Mapping):
        raise MarketError("Market submission metadata must be a JSON object")
    doc = dict(data)
    check_finite_json(doc, "market_submission")
    _validate_against_schema(doc, "market-submission-1.0.0.schema.json", "market_submission")

    norm_email = normalize_email(doc["maintainer_email"])
    if doc["maintainer_email"] != norm_email:
        raise MarketError("Submission maintainer_email must be normalized lowercase")

    parsed = parse_artifact_id(doc["artifact_id"], kind=doc["kind"], allow_user_namespace=False)
    if doc["publisher"] != parsed.publisher:
        raise MarketError(
            f"Submission publisher {doc['publisher']!r} does not match artifact_id {doc['artifact_id']!r}"
        )
    filename = check_relative_path(doc["package_filename"], "package_filename")
    if "/" in filename:
        raise MarketError("package_filename must be a basename without directory separators")
    expected_ext = ".device.zip" if doc["kind"] == "device_model" else ".algorithm.zip"
    if not filename.endswith(expected_ext):
        raise MarketError(
            f"package_filename {filename!r} must end with {expected_ext!r} for kind {doc['kind']!r}"
        )
    return doc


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
        return validate_market_submission(parsed)
    return None


def submission_version_label(submission: Mapping[str, Any]) -> str:
    """Return canonical version directory label (`r<N>` for device_model, `<semver>` for plugins)."""
    if submission.get("kind") == "device_model":
        return f"r{submission['revision']}"
    return str(submission["version"])


def _check_nested_object_schemas(node: Mapping[str, Any], path: str) -> None:
    if node.get("type") == "object" and node.get("additionalProperties") is not False:
        raise MarketError(f"{path} must declare additionalProperties: false")
    props = node.get("properties")
    if isinstance(props, Mapping):
        for k, v in props.items():
            if isinstance(v, Mapping):
                _check_nested_object_schemas(v, f"{path}.properties.{k}")
    for key in ("$defs", "definitions"):
        defs = node.get(key)
        if isinstance(defs, Mapping):
            for k, v in defs.items():
                if isinstance(v, Mapping):
                    _check_nested_object_schemas(v, f"{path}.{key}.{k}")
    items = node.get("items")
    if isinstance(items, Mapping):
        _check_nested_object_schemas(items, f"{path}.items")
    for comb in ("allOf", "anyOf", "oneOf"):
        branches = node.get(comb)
        if isinstance(branches, list):
            for idx, branch in enumerate(branches):
                if isinstance(branch, Mapping):
                    _check_nested_object_schemas(branch, f"{path}.{comb}[{idx}]")


def load_plugin_manifest(
    manifest_path: str | Path,
    *,
    check_compat: bool = True,
) -> dict[str, Any]:
    target = Path(manifest_path)
    if not target.is_file():
        raise MarketError(f"Missing plugin.yaml: {target}")
    raw = load_safe_yaml(target.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping):
        raise MarketError("plugin.yaml top-level must be a YAML mapping")
    data = dict(raw)
    check_finite_json(data, "plugin.yaml")
    _validate_against_schema(data, "plugin-1.0.0.schema.json", "plugin.yaml")
    compat_pies = str(data["compatibility"]["pies"])
    validate_version_constraint_syntax(compat_pies, target_name="pies")
    if check_compat:
        check_version_constraint(
            CURRENT_PIES_VERSION,
            compat_pies,
            target_name="pies",
        )
    _check_nested_object_schemas(data["parameters_schema"], "parameters_schema")
    return data


def _scan_dir_files(plugin_dir: Path) -> tuple[set[str], set[str]]:
    files: set[str] = set()
    dirs: set[str] = set()
    for dirpath, dirnames, filenames in os.walk(plugin_dir, topdown=True, followlinks=False):
        cur = Path(dirpath)
        rel = cur.relative_to(plugin_dir)
        kept: list[str] = []
        for d in sorted(dirnames):
            if d in _COPY_IGNORE_DIRS:
                continue
            if (cur / d).is_symlink():
                raise MarketError(f"Symlink forbidden in plugin directory: {cur / d}")
            kept.append(d)
            rel_d = (rel / d).as_posix() if rel != Path(".") else d
            dirs.add(rel_d)
        dirnames[:] = kept
        for f in sorted(filenames):
            fp = cur / f
            if fp.suffix.lower() in _COPY_IGNORE_SUFFIXES:
                continue
            if fp.is_symlink():
                raise MarketError(f"Symlink forbidden in plugin directory: {fp}")
            rel_f = (rel / f).as_posix() if rel != Path(".") else f
            if f in _FORBIDDEN_FILES or rel_f in _FORBIDDEN_FILES:
                raise MarketError(f"Forbidden file in plugin package: {rel_f}")
            files.add(rel_f)
    return files, dirs


def _scan_zip_files(zip_path: Path) -> tuple[dict[str, Any], set[str], set[str]]:
    files: set[str] = set()
    dirs: set[str] = set()
    manifest_bytes: bytes | None = None
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            unix_mode = info.external_attr >> 16
            if stat.S_ISLNK(unix_mode):
                raise MarketError(f"Symlink forbidden in plugin ZIP: {info.filename}")
            is_dir = info.is_dir() or info.filename.endswith("/")
            raw = info.filename.rstrip("/") if is_dir else info.filename
            if raw in ("", "."):
                continue
            rel = check_relative_path(raw, "zip_entry")
            if is_dir:
                dirs.add(rel)
            else:
                if PurePosixPath(rel).name in _FORBIDDEN_FILES:
                    raise MarketError(f"Forbidden file in plugin ZIP: {rel}")
                files.add(rel)
                if rel == "plugin.yaml":
                    manifest_bytes = zf.read(info.filename)
    if manifest_bytes is None:
        raise MarketError(f"Plugin ZIP missing root plugin.yaml: {zip_path}")
    raw_manifest = load_safe_yaml(manifest_bytes.decode("utf-8"))
    if not isinstance(raw_manifest, Mapping):
        raise MarketError("plugin.yaml top-level must be a YAML mapping")
    data = dict(raw_manifest)
    check_finite_json(data, "plugin.yaml")
    _validate_against_schema(data, "plugin-1.0.0.schema.json", "plugin.yaml")
    validate_version_constraint_syntax(str(data["compatibility"]["pies"]), target_name="pies")
    _check_nested_object_schemas(data["parameters_schema"], "parameters_schema")
    return data, files, dirs


def validate_plugin_package(
    source: str | Path,
    *,
    run_tests: bool = False,
    require_market_fields: bool = True,
) -> dict[str, Any]:
    del run_tests
    path = Path(source)
    if path.is_dir():
        files, dirs = _scan_dir_files(path)
        manifest = load_plugin_manifest(path / "plugin.yaml", check_compat=False)
        for doc_file in OPTIONAL_DOC_FILENAMES.values():
            if doc_file in files:
                validate_doc_bytes((path / doc_file).read_bytes(), label=doc_file)
        media_count = 0
        for rel in sorted(files):
            if rel.startswith("assets/"):
                media_count += 1
                if media_count > MAX_MEDIA_FILES:
                    raise MarketError(f"Too many media files under assets/: > {MAX_MEDIA_FILES}")
                validate_media_entry(rel, (path / rel).read_bytes())
    elif path.is_file():
        manifest, files, dirs = _scan_zip_files(path)
        with zipfile.ZipFile(path, "r") as zf:
            for doc_file in OPTIONAL_DOC_FILENAMES.values():
                if doc_file in files:
                    validate_doc_bytes(zf.read(doc_file), label=doc_file)
            media_count = 0
            for rel in sorted(files):
                if rel.startswith("assets/"):
                    media_count += 1
                    if media_count > MAX_MEDIA_FILES:
                        raise MarketError(f"Too many media files under assets/: > {MAX_MEDIA_FILES}")
                    validate_media_entry(rel, zf.read(rel))
    else:
        raise MarketError(f"Plugin package does not exist: {path}")

    kind = str(manifest["kind"])
    plugin_id = str(manifest["plugin_id"])
    parse_artifact_id(plugin_id, kind=kind, allow_user_namespace=not require_market_fields)
    parse_semver(manifest["version"])

    if require_market_fields:
        if not manifest.get("license"):
            raise MarketError("Market plugin.yaml must declare non-empty license")
        for req_doc in ("README.md", "LICENSE"):
            if req_doc not in files:
                raise MarketError(f"Market plugin package missing required {req_doc}")

    entrypoint = manifest["runtime"]["entrypoint"]
    for tok in entrypoint:
        if tok.startswith(("-", "/")) or "\\" in tok:
            continue
        if tok.startswith("./") or tok.endswith((".py", ".sh")):
            rel_tok = tok.lstrip("./") if tok.startswith("./") else tok
            norm_tok = check_relative_path(rel_tok, "runtime.entrypoint")
            if norm_tok not in files:
                raise MarketError(f"runtime.entrypoint script not found in plugin package: {tok!r}")

    req_rel = manifest["runtime"].get("requirements")
    if req_rel is not None:
        norm_req = check_relative_path(req_rel, "runtime.requirements")
        if norm_req not in files:
            raise MarketError(f"runtime.requirements file missing: {req_rel!r}")

    tests = manifest.get("tests") or ()
    if require_market_fields and not tests:
        raise MarketError("Market plugin.yaml must declare at least one self-test case")
    seen_ids: set[str] = set()
    for case in tests:
        cid = str(case["id"])
        if cid in seen_ids:
            raise MarketError(f"Duplicate test case id: {cid!r}")
        seen_ids.add(cid)
        if "in" in case:
            norm_in = check_relative_path(str(case["in"]).rstrip("/"), "tests.in")
            norm_exp = check_relative_path(str(case["expected"]).rstrip("/"), "tests.expected")
            if norm_in not in dirs and not any(f.startswith(f"{norm_in}/") for f in files):
                raise MarketError(f"Test case {cid!r} input directory missing: {norm_in}")
            if not any(f.startswith(f"{norm_exp}/") for f in files):
                raise MarketError(f"Test case {cid!r} expected directory empty or missing: {norm_exp}")
        else:
            norm_in = check_relative_path(str(case["input"]), "tests.input")
            norm_exp = check_relative_path(str(case["expected"]), "tests.expected")
            if norm_in not in files or norm_exp not in files:
                raise MarketError(f"Test case {cid!r} single-file fixture missing")

    resources = manifest["resources"]
    for key in ("cpu", "memory_mb", "timeout_seconds", "process_limit"):
        if resources["default"][key] > resources["maximum"][key]:
            raise MarketError(f"resources.default.{key} exceeds resources.maximum.{key}")

    return {
        "plugin_id": plugin_id,
        "version": str(manifest["version"]),
        "kind": kind,
        "license": str(manifest.get("license") or ""),
        "consumes": list(manifest["consumes"]),
        "produces": list(manifest["produces"]),
        "manifest": manifest,
    }


def _write_deterministic_zip(dest: Path, rel_files: list[tuple[str, Path]]) -> dict[str, Any]:
    dest.parent.mkdir(parents=True, exist_ok=True)
    sorted_files = sorted(rel_files, key=lambda item: item[0])
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for rel_posix, fp in sorted_files:
            zinfo = zipfile.ZipInfo(filename=rel_posix, date_time=_FIXED_ZIP_TIME)
            zinfo.compress_type = zipfile.ZIP_DEFLATED
            zinfo.external_attr = (0o100644 & 0xFFFF) << 16
            zf.writestr(zinfo, fp.read_bytes())
    raw = dest.read_bytes()
    return {
        "path": str(dest),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "size_bytes": len(raw),
    }


def collect_dir_data_files(device_dir: Path) -> dict[str, bytes]:
    """Collect regular `data/*.csv` files under a device directory."""
    data_dir = device_dir / "data"
    if not data_dir.exists():
        return {}
    if data_dir.is_symlink() or not data_dir.is_dir():
        raise MarketError(f"data must be a regular directory: {data_dir}")
    bundled: dict[str, bytes] = {}
    for fp in sorted(data_dir.rglob("*")):
        if fp.is_symlink():
            raise MarketError(f"Symlink forbidden under data/: {fp}")
        if fp.is_dir():
            continue
        rel = f"data/{fp.relative_to(data_dir).as_posix()}"
        if not rel.endswith(".csv"):
            raise MarketError(f"Only .csv files are allowed under data/: {rel!r}")
        bundled[rel] = fp.read_bytes()
    return bundled


def pack_device_package(
    source_dir: str | Path,
    *,
    device_id: str,
    output_path: str | Path,
) -> dict[str, Any]:
    """Deterministically pack a validated device directory into `<id>-r<rev>.device.zip`."""
    src = Path(source_dir)
    if not src.is_dir():
        raise MarketError(f"Device package directory does not exist: {src}")
    rel_files: list[tuple[str, Path]] = []
    yaml_name = f"{device_id}.device.yaml"
    yaml_path = src / yaml_name
    if not yaml_path.is_file() or yaml_path.is_symlink():
        raise MarketError(f"Missing device YAML in {src}: {yaml_name}")
    rel_files.append((yaml_name, yaml_path))
    meta_path = src / "meta.yaml"
    if meta_path.is_file() and not meta_path.is_symlink():
        rel_files.append(("meta.yaml", meta_path))
    for doc_name in OPTIONAL_DOC_FILENAMES.values():
        doc_path = src / doc_name
        if doc_path.is_file() and not doc_path.is_symlink():
            rel_files.append((doc_name, doc_path))
    for sub_dir in ("assets", "data"):
        root_sub = src / sub_dir
        if not root_sub.is_dir():
            continue
        for fp in sorted(root_sub.rglob("*")):
            if fp.is_symlink():
                raise MarketError(f"Symlink forbidden in device package: {fp}")
            if fp.is_file():
                rel_files.append((f"{sub_dir}/{fp.relative_to(root_sub).as_posix()}", fp))
    if len(rel_files) > MAX_DEVICE_PACKAGE_ENTRIES:
        raise MarketError(
            f"Device package exceeds max entries ({MAX_DEVICE_PACKAGE_ENTRIES}): {len(rel_files)}"
        )
    total_bytes = sum(fp.stat().st_size for _, fp in rel_files)
    if total_bytes > MAX_DEVICE_PACKAGE_BYTES:
        raise MarketError(
            f"Device package exceeds max uncompressed size ({MAX_DEVICE_PACKAGE_BYTES} bytes): {total_bytes}"
        )
    return _write_deterministic_zip(Path(output_path), rel_files)


def pack_plugin_package(
    source_dir: str | Path,
    *,
    output_path: str | Path,
    run_validate: bool = True,
    require_market_fields: bool = True,
) -> dict[str, Any]:
    src = Path(source_dir)
    if run_validate:
        validate_plugin_package(src, run_tests=False, require_market_fields=require_market_fields)
    dest = Path(output_path)

    rel_files: list[tuple[str, Path]] = []
    for dirpath, dirnames, filenames in os.walk(src, topdown=True, followlinks=False):
        cur = Path(dirpath)
        dirnames[:] = sorted(d for d in dirnames if d not in _COPY_IGNORE_DIRS)
        rel = cur.relative_to(src)
        for fname in sorted(filenames):
            fp = cur / fname
            if fp.suffix.lower() in _COPY_IGNORE_SUFFIXES:
                continue
            rel_posix = (rel / fname).as_posix() if rel != Path(".") else fname
            rel_files.append((rel_posix, fp))
    return _write_deterministic_zip(dest, rel_files)


def validate_stage_outputs(
    kind: str,
    out_dir: str | Path,
    *,
    produces: list[str] | tuple[str, ...] = (),
) -> None:
    """Validate stage container output files against single-source contracts/schemas/."""
    out = Path(out_dir)
    if kind == "predictor":
        data = read_json_file(out / "prediction.json")
        if (
            not isinstance(data, Mapping)
            or data.get("schema") != "ies.prediction-output"
            or data.get("schema_version") != "1.0.0"
            or not isinstance(data.get("predictions"), list)
        ):
            raise MarketError("prediction.json invalid: expected ies.prediction-output@1.0.0")
        return
    if kind == "generator":
        manifest_path = out / "bundle" / "bundle.yaml"
        if not manifest_path.is_file():
            raise MarketError("generator output missing bundle/bundle.yaml")
        data = load_safe_yaml(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(data, Mapping):
            raise MarketError("bundle/bundle.yaml must be a mapping")
        _validate_against_schema(data, "solver-bundle-1.0.0.schema.json", "bundle/bundle.yaml")
        return
    if kind == "solver":
        data = read_json_file(out / "primal_solution.json")
        _validate_against_schema(data, "primal-solution-1.0.0.schema.json", "primal_solution.json")
        return
    if kind == "algorithm":
        data = read_json_file(out / "solution.json")
        _validate_against_schema(data, "engineering-solution-1.0.0.schema.json", "solution.json")
        return
    if kind == "evaluator":
        if "ies.financial-evaluation@1.0.0" in produces:
            data = read_json_file(out / "financial_evaluation.json")
            _validate_against_schema(
                data, "financial-evaluation-1.0.0.schema.json", "financial_evaluation.json"
            )
            return
        data = read_json_file(out / "evaluation_report.json")
        _validate_against_schema(
            data, "evaluation-report-1.0.0.schema.json", "evaluation_report.json"
        )
        return
    raise MarketError(f"Unsupported stage kind for output validation: {kind!r}")
