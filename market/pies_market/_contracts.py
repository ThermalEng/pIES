"""Self-contained market schema validation and deterministic packaging helpers.

Reads single-source public JSON Schemas directly from `contracts/schemas/`.
Zero `pies_sdk` and zero `backend` dependencies.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import tempfile
import zipfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import Any

from contracts import SCHEMAS_DIR
from contracts import public_format as fmt
from jsonschema import Draft202012Validator

CURRENT_PIES_VERSION = "2.0.0"
MARKET_INDEX_SCHEMA = "ies.market-index"
MARKET_INDEX_VERSION = "1.0.0"
MARKET_SUBMISSION_SCHEMA = "ies.market-submission"
MARKET_SUBMISSION_VERSION = "1.0.0"
_JSON_FENCE_RE = re.compile(r"```json\s*\n(.*?)\n```", re.DOTALL)

PLUGIN_KINDS: tuple[str, ...] = ("data_generator", "generator", "solver", "evaluator", "algorithm")
_FORBIDDEN_FILES = frozenset({"Dockerfile", ".dockerignore"})
_COPY_IGNORE_DIRS = frozenset({"__pycache__", ".git", ".pytest_cache"})
_COPY_IGNORE_SUFFIXES = frozenset({".pyc", ".pyo"})

MAX_DOC_BYTES = fmt.MAX_ARTIFACT_DOC_BYTES
MAX_MEDIA_FILES = fmt.MAX_ARTIFACT_MEDIA_FILES
MAX_MEDIA_FILE_BYTES = fmt.MAX_ARTIFACT_MEDIA_FILE_BYTES
MAX_DEVICE_ZIP_COMPRESSED_BYTES = fmt.MAX_DEVICE_ZIP_COMPRESSED_BYTES
MAX_DEVICE_ZIP_UNCOMPRESSED_BYTES = fmt.MAX_DEVICE_ZIP_UNCOMPRESSED_BYTES
MAX_DEVICE_PACKAGE_ENTRIES = fmt.MAX_DEVICE_ZIP_ENTRIES
MAX_DEVICE_PACKAGE_BYTES = fmt.MAX_DEVICE_ZIP_UNCOMPRESSED_BYTES
MAX_PLUGIN_ZIP_COMPRESSED_BYTES = fmt.MAX_PLUGIN_ZIP_COMPRESSED_BYTES
MAX_PLUGIN_ZIP_UNCOMPRESSED_BYTES = fmt.MAX_PLUGIN_ZIP_UNCOMPRESSED_BYTES
MAX_PLUGIN_ZIP_ENTRIES = fmt.MAX_PLUGIN_ZIP_ENTRIES
BUNDLED_CSV_SCHEMAS = fmt.BUNDLED_CSV_SCHEMAS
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
_SLUG_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_PUB_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,31}$")
FORBIDDEN_REGISTRY_PUBLISHERS = frozenset({"user", "admin", "system", "official"})

_FIXED_ZIP_TIME = (2020, 1, 1, 0, 0, 0)


class MarketError(ValueError):
    """Base error for pIES market validation, packaging, and export."""


class SafeYamlError(MarketError):
    """Raised on invalid or unsafe YAML input."""


def load_safe_yaml(text: str) -> Any:
    try:
        return fmt.load_safe_yaml(text)
    except fmt.SafeYamlError as exc:
        raise SafeYamlError(str(exc)) from exc


def check_finite_json(value: Any, label: str = "value") -> None:
    try:
        fmt.check_finite_json(value, label)
    except fmt.PublicFormatError as exc:
        raise MarketError(str(exc)) from exc


def public_currency_vocabulary() -> tuple[frozenset[str], Mapping[str, str]]:
    """Return single-source public currencies and currency aliases from ``contracts.public_format``."""
    return fmt.PUBLIC_CURRENCIES, fmt.PUBLIC_CURRENCY_ALIASES


def device_tag_limits() -> tuple[int, int]:
    """Return ``(max_tags, max_tag_len)`` directly from ``device-model-1.0.0.schema.json``."""
    return fmt.device_tag_limits()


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
    try:
        return fmt.check_relative_path(raw, field_name)
    except fmt.PublicFormatError as exc:
        raise MarketError(str(exc)) from exc


def validate_safe_svg(raw_bytes: bytes, *, label: str = "svg") -> None:
    """Validate UTF-8 well-formed `<svg>` without scripts, event handlers, entities, or HTML."""
    try:
        fmt.validate_safe_svg(raw_bytes, label=label)
    except fmt.PublicFormatError as exc:
        raise MarketError(str(exc)) from exc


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
    try:
        return fmt.parse_semver(version)
    except fmt.PublicFormatError as exc:
        raise MarketError(str(exc)) from exc


def validate_version_constraint_syntax(
    constraint: str, *, target_name: str = "pies"
) -> tuple[tuple[str, tuple[int, int, int]], ...]:
    """Validate semver constraint syntax via single-source ``contracts.public_format``."""
    try:
        return fmt.parse_version_constraint_clauses(constraint, target_name=target_name)
    except fmt.PublicFormatError as exc:
        raise MarketError(str(exc)) from exc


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


@lru_cache(maxsize=32)
def load_contract_schema(filename: str) -> dict[str, Any]:
    path = SCHEMAS_DIR / filename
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
    try:
        return fmt.normalize_email(email)
    except fmt.PublicFormatError as exc:
        raise MarketError(str(exc)) from exc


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
    return fmt.submission_version_label(submission)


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


def _validate_pure_unit_str(unit: object, label: str) -> str:
    if not isinstance(unit, str) or not unit.strip():
        raise MarketError(f"{label} must be a non-empty pure public unit string")
    text = unit.strip()
    try:
        fmt.parse_public_unit_tokens(text)
    except fmt.PublicFormatError as exc:
        raise MarketError(f"{label} uses invalid or unregistered unit {text!r}: {exc}") from exc
    return text


def _resolve_local_schema_ref(root_schema: Mapping[str, Any], ref: str) -> Mapping[str, Any] | None:
    if not ref.startswith("#/"):
        return None
    curr: Any = root_schema
    for raw_seg in ref[2:].split("/"):
        seg = raw_seg.replace("~1", "/").replace("~0", "~")
        if not isinstance(curr, Mapping) or seg not in curr:
            return None
        curr = curr[seg]
    return curr if isinstance(curr, Mapping) else None


def _resolve_schema_node_market(
    root_schema: Mapping[str, Any],
    node: Mapping[str, Any],
    seen_refs: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    ref = node.get("$ref")
    if not isinstance(ref, str) or ref in seen_refs:
        return dict(node)
    target = _resolve_local_schema_ref(root_schema, ref)
    if target is None:
        return dict(node)
    merged = _resolve_schema_node_market(root_schema, target, seen_refs | {ref})
    for k, v in node.items():
        if k != "$ref":
            merged[k] = v
    return merged


def _schema_declares_device_interface_market(
    root_schema: Mapping[str, Any],
    node: Mapping[str, Any],
    seen_refs: frozenset[str] = frozenset(),
) -> bool:
    raw_ref = node.get("$ref")
    if isinstance(raw_ref, str):
        if raw_ref in seen_refs:
            return False
        seen_refs = seen_refs | {raw_ref}
    resolved = _resolve_schema_node_market(root_schema, node)
    proj_ref = resolved.get("project_reference")
    if isinstance(proj_ref, Mapping) and proj_ref.get("kind") == "device_interface":
        return True
    for comb in ("allOf", "anyOf", "oneOf"):
        branches = resolved.get(comb)
        if isinstance(branches, list):
            for branch in branches:
                if isinstance(branch, Mapping) and _schema_declares_device_interface_market(
                    root_schema, branch, seen_refs
                ):
                    return True
    return False


def _validate_factor_ref_schema_shape_market(
    root_schema: Mapping[str, Any],
    node: Mapping[str, Any],
    *,
    path: str,
    seen_refs: frozenset[str] = frozenset(),
) -> None:
    raw_ref = node.get("$ref")
    if isinstance(raw_ref, str):
        if raw_ref in seen_refs:
            return
        seen_refs = seen_refs | {raw_ref}
    resolved = _resolve_schema_node_market(root_schema, node)
    props = resolved.get("properties")
    req = resolved.get("required")
    req_set = {str(k) for k in req} if isinstance(req, list) else set()
    if isinstance(props, Mapping) or req_set:
        kind_schema = (
            _resolve_schema_node_market(root_schema, props["kind"])
            if isinstance(props, Mapping) and isinstance(props.get("kind"), Mapping)
            else {}
        )
        const_kind = kind_schema.get("const")
        enum_kind = kind_schema.get("enum")
        pinned_kind: str | None = None
        if const_kind in ("constant", "dataset_column"):
            pinned_kind = str(const_kind)
        elif (
            isinstance(enum_kind, list)
            and len(enum_kind) == 1
            and enum_kind[0] in ("constant", "dataset_column")
        ):
            pinned_kind = str(enum_kind[0])
        if pinned_kind == "constant":
            allowed_keys = {"kind", "value", "unit"}
        elif pinned_kind == "dataset_column":
            allowed_keys = {"kind", "dataset_id", "column"}
        else:
            allowed_keys = {"kind", "value", "unit", "dataset_id", "column"}
        declared_keys = (set(props) if isinstance(props, Mapping) else set()) | req_set
        extra_keys = sorted(declared_keys - allowed_keys)
        if extra_keys:
            raise MarketError(
                f"{path} declares factor_reference with incompatible properties: {extra_keys}"
            )
    for comb in ("oneOf", "anyOf", "allOf"):
        branches = resolved.get(comb)
        if isinstance(branches, list):
            for idx, branch in enumerate(branches):
                if isinstance(branch, Mapping):
                    _validate_factor_ref_schema_shape_market(
                        root_schema, branch, path=f"{path}.{comb}[{idx}]", seen_refs=seen_refs
                    )


def _validate_schema_annotations_market(
    root_schema: Mapping[str, Any],
    node: Mapping[str, Any],
    *,
    path: str,
    sibling_properties: Mapping[str, Any] | None,
    in_defs_root: bool = False,
    seen_refs: frozenset[str] = frozenset(),
) -> None:
    raw_ref = node.get("$ref")
    if isinstance(raw_ref, str):
        if raw_ref in seen_refs:
            return
        seen_refs = seen_refs | {raw_ref}
    resolved = _resolve_schema_node_market(root_schema, node)

    if "unit" in resolved:
        _validate_pure_unit_str(resolved["unit"], f"{path}.unit")

    proj_ref = resolved.get("project_reference")
    if isinstance(proj_ref, Mapping) and proj_ref.get("unit_compatible_with") is not None:
        _validate_pure_unit_str(
            proj_ref["unit_compatible_with"], f"{path}.project_reference.unit_compatible_with"
        )

    data_ref = resolved.get("data_reference")
    if isinstance(data_ref, Mapping):
        if data_ref.get("unit_compatible_with") is not None:
            _validate_pure_unit_str(
                data_ref["unit_compatible_with"], f"{path}.data_reference.unit_compatible_with"
            )
        ref_props = resolved.get("properties")
        if isinstance(ref_props, Mapping):
            extra_props = sorted(set(ref_props) - {"dataset_id", "column"})
            if extra_props:
                raise MarketError(
                    f"{path} data_reference only allows dataset_id and column, got {extra_props}"
                )

    factor_ref = resolved.get("factor_reference")
    if isinstance(factor_ref, Mapping):
        _validate_factor_ref_schema_shape_market(root_schema, resolved, path=path)
        _validate_pure_unit_str(
            factor_ref.get("product_unit_compatible_with"),
            f"{path}.factor_reference.product_unit_compatible_with",
        )
        port_field = factor_ref.get("port_field")
        if not isinstance(port_field, str) or not port_field.strip():
            raise MarketError(f"{path}.factor_reference.port_field must be a non-empty string")
        if not in_defs_root:
            if not isinstance(sibling_properties, Mapping) or port_field not in sibling_properties:
                raise MarketError(
                    f"{path}.factor_reference.port_field={port_field!r} must reference a sibling property"
                )
            sib = sibling_properties[port_field]
            if not isinstance(sib, Mapping) or not _schema_declares_device_interface_market(
                root_schema, sib
            ):
                raise MarketError(
                    f"{path}.factor_reference.port_field={port_field!r} target must declare "
                    "project_reference.kind == 'device_interface'"
                )

    props = resolved.get("properties")
    if isinstance(props, Mapping):
        for prop_name, prop_schema in props.items():
            if isinstance(prop_schema, Mapping):
                _validate_schema_annotations_market(
                    root_schema,
                    prop_schema,
                    path=f"{path}.properties.{prop_name}",
                    sibling_properties=props,
                    in_defs_root=False,
                    seen_refs=seen_refs,
                )

    items = resolved.get("items")
    if isinstance(items, Mapping):
        _validate_schema_annotations_market(
            root_schema,
            items,
            path=f"{path}.items",
            sibling_properties=None,
            in_defs_root=False,
            seen_refs=seen_refs,
        )

    for comb in ("allOf", "anyOf", "oneOf"):
        branches = resolved.get(comb)
        if isinstance(branches, list):
            for idx, branch in enumerate(branches):
                if isinstance(branch, Mapping):
                    _validate_schema_annotations_market(
                        root_schema,
                        branch,
                        path=f"{path}.{comb}[{idx}]",
                        sibling_properties=sibling_properties,
                        in_defs_root=in_defs_root,
                        seen_refs=seen_refs,
                    )

    for defs_key in ("$defs", "definitions"):
        defs = node.get(defs_key)
        if isinstance(defs, Mapping):
            for def_name, def_schema in defs.items():
                if isinstance(def_schema, Mapping):
                    _validate_schema_annotations_market(
                        root_schema,
                        def_schema,
                        path=f"{path}.{defs_key}.{def_name}",
                        sibling_properties=None,
                        in_defs_root=True,
                        seen_refs=seen_refs,
                    )


def _check_preset_values_portable_market(
    root_schema: Mapping[str, Any],
    node: Mapping[str, Any],
    value: Any,
    *,
    path: str,
) -> None:
    if value is None:
        return
    resolved = _resolve_schema_node_market(root_schema, node)
    if isinstance(resolved.get("project_reference"), Mapping):
        raise MarketError(f"{path} in parameter_presets must not contain project_reference")
    if isinstance(resolved.get("data_reference"), Mapping):
        raise MarketError(f"{path} in parameter_presets must not contain data_reference")
    if isinstance(resolved.get("factor_reference"), Mapping) and isinstance(value, Mapping):
        if value.get("kind") == "dataset_column":
            raise MarketError(f"{path} in parameter_presets must not contain dataset_column factor")
        if value.get("kind") == "constant":
            _validate_pure_unit_str(value.get("unit"), f"{path}.unit")

    def _with_defs(branch: Mapping[str, Any]) -> dict[str, Any]:
        out = dict(branch)
        for dk in ("$defs", "definitions"):
            if dk in root_schema and dk not in out:
                out[dk] = root_schema[dk]
        return out

    for comb in ("oneOf", "anyOf", "allOf"):
        branches = resolved.get(comb)
        if isinstance(branches, list):
            for branch in branches:
                if not isinstance(branch, Mapping):
                    continue
                if comb == "allOf" or Draft202012Validator(_with_defs(branch)).is_valid(value):
                    _check_preset_values_portable_market(root_schema, branch, value, path=path)
                    if comb == "oneOf":
                        break

    if isinstance(value, Mapping):
        props = resolved.get("properties")
        if isinstance(props, Mapping):
            for k, v in value.items():
                if isinstance(props.get(k), Mapping):
                    _check_preset_values_portable_market(
                        root_schema, props[k], v, path=f"{path}.{k}"
                    )
    elif isinstance(value, list):
        items = resolved.get("items")
        if isinstance(items, Mapping):
            for idx, item_val in enumerate(value):
                _check_preset_values_portable_market(
                    root_schema, items, item_val, path=f"{path}.{idx}"
                )


def _is_structural_dataset_ref_market(val: Mapping[str, Any]) -> bool:
    if "dataset_id" not in val or "column" not in val:
        return False
    ds_id = val.get("dataset_id")
    valid_id = (
        (isinstance(ds_id, int) and not isinstance(ds_id, bool) and ds_id >= 1)
        or (isinstance(ds_id, str) and bool(re.fullmatch(r"[1-9]\d*", ds_id.strip())))
    )
    if not valid_id:
        return False
    col = val.get("column")
    if not isinstance(col, str) or not col.strip():
        return False
    if "kind" in val:
        return val.get("kind") == "dataset_column" and set(val.keys()) <= {
            "kind",
            "dataset_id",
            "column",
        }
    return set(val.keys()) <= {"dataset_id", "column"}


def _scan_structural_dataset_refs_market(val: Any, path: str) -> None:
    if isinstance(val, Mapping):
        if _is_structural_dataset_ref_market(val):
            raise MarketError(
                f"{path} in parameter_presets must not contain dataset_id/column references"
            )
        for k, v in val.items():
            _scan_structural_dataset_refs_market(v, f"{path}.{k}")
    elif isinstance(val, list):
        for idx, item in enumerate(val):
            _scan_structural_dataset_refs_market(item, f"{path}.{idx}")


def _validate_plugin_manifest_semantics(data: Mapping[str, Any]) -> None:
    params_schema = data["parameters_schema"]
    _validate_schema_annotations_market(
        params_schema, params_schema, path="parameters_schema", sibling_properties=None
    )

    seen_ind: set[str] = set()
    for idx, item in enumerate(data.get("indicators") or ()):
        ind_id = str(item["id"])
        if ind_id in seen_ind:
            raise MarketError(f"Duplicate indicator id in indicators[{idx}]: {ind_id!r}")
        seen_ind.add(ind_id)
        _validate_pure_unit_str(item.get("unit"), f"indicators[{idx}].unit")

    seen_fp: set[str] = set()
    for idx, item in enumerate(data.get("factor_presets") or ()):
        fp_id = str(item["id"])
        if fp_id in seen_fp:
            raise MarketError(f"Duplicate factor_preset id in factor_presets[{idx}]: {fp_id!r}")
        seen_fp.add(fp_id)
        _validate_pure_unit_str(item.get("unit"), f"factor_presets[{idx}].unit")

    seen_pp: set[str] = set()
    schema_validator = Draft202012Validator(params_schema)
    for idx, item in enumerate(data.get("parameter_presets") or ()):
        pp_id = str(item["id"])
        if pp_id in seen_pp:
            raise MarketError(f"Duplicate parameter_preset id in parameter_presets[{idx}]: {pp_id!r}")
        seen_pp.add(pp_id)
        values = item["values"]
        errors = sorted(schema_validator.iter_errors(values), key=lambda e: list(e.absolute_path))
        if errors:
            first = errors[0]
            loc = "/".join(str(p) for p in first.absolute_path) or "<root>"
            raise MarketError(
                f"parameter_presets[{idx}].values invalid against parameters_schema [{loc}]: "
                f"{first.message}"
            )
        _check_preset_values_portable_market(
            params_schema,
            params_schema,
            values,
            path=f"parameter_presets[{idx}].values",
        )
        _scan_structural_dataset_refs_market(values, f"parameter_presets[{idx}].values")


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
    _validate_plugin_manifest_semantics(data)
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
    zip_size = zip_path.stat().st_size
    if zip_size > MAX_PLUGIN_ZIP_COMPRESSED_BYTES:
        raise MarketError(
            f"{zip_path}: plugin ZIP compressed size exceeds limit "
            f"({zip_size} > {MAX_PLUGIN_ZIP_COMPRESSED_BYTES} bytes)"
        )
    files: set[str] = set()
    dirs: set[str] = set()
    manifest_bytes: bytes | None = None
    total_uncompressed = 0
    with zipfile.ZipFile(zip_path, "r") as zf:
        infos = zf.infolist()
        if len(infos) > MAX_PLUGIN_ZIP_ENTRIES:
            raise MarketError(
                f"{zip_path}: plugin ZIP exceeds max entries "
                f"({len(infos)} > {MAX_PLUGIN_ZIP_ENTRIES})"
            )
        for info in infos:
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
                if info.file_size < 0:
                    raise MarketError(f"{zip_path}: negative ZIP entry size for {rel!r}")
                total_uncompressed += info.file_size
                if total_uncompressed > MAX_PLUGIN_ZIP_UNCOMPRESSED_BYTES:
                    raise MarketError(
                        f"{zip_path}: plugin ZIP uncompressed size exceeds limit "
                        f"({total_uncompressed} > {MAX_PLUGIN_ZIP_UNCOMPRESSED_BYTES} bytes)"
                    )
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
    _validate_plugin_manifest_semantics(data)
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
            rel_tok = tok.removeprefix("./") if tok.startswith("./") else tok
            norm_tok = check_relative_path(rel_tok, "runtime.entrypoint")
            if norm_tok not in files:
                raise MarketError(f"runtime.entrypoint script not found in plugin package: {tok!r}")

    req_rel = manifest["runtime"].get("requirements")
    if req_rel is not None:
        norm_req = check_relative_path(req_rel, "runtime.requirements")
        if norm_req not in files:
            raise MarketError(f"runtime.requirements file missing: {req_rel!r}")

    migration = manifest.get("migration")
    if isinstance(migration, Mapping):
        validate_version_constraint_syntax(
            str(migration["from_versions"]), target_name="migration.from_versions"
        )
        mig_entry = migration["entrypoint"]
        if not isinstance(mig_entry, list) or not mig_entry:
            raise MarketError("migration.entrypoint must be a non-empty command array")
        mig_script_found = False
        for idx, raw_tok in enumerate(mig_entry):
            tok = str(raw_tok)
            if "\\" in tok:
                raise MarketError(f"migration.entrypoint contains illegal backslash: {tok!r}")
            if idx == 0:
                if tok.startswith(("/", "./")) or "/" in tok or tok.endswith((".py", ".sh")):
                    if tok.startswith("/"):
                        raise MarketError(
                            f"migration.entrypoint must use package-relative script path: {tok!r}"
                        )
                    rel_tok = tok.removeprefix("./") if tok.startswith("./") else tok
                    norm_tok = check_relative_path(rel_tok, "migration.entrypoint")
                    if norm_tok not in files:
                        raise MarketError(
                            f"migration.entrypoint script not found in plugin package: {tok!r}"
                        )
                    mig_script_found = True
                    break
                continue
            if tok in ("-c", "-m", "-e"):
                raise MarketError(
                    f"migration.entrypoint forbids inline/module flag {tok!r}; declare a script file"
                )
            if tok.startswith("-"):
                continue
            if tok.startswith("/"):
                raise MarketError(
                    f"migration.entrypoint must use package-relative script path: {tok!r}"
                )
            rel_tok = tok.removeprefix("./") if tok.startswith("./") else tok
            norm_tok = check_relative_path(rel_tok, "migration.entrypoint")
            if norm_tok not in files:
                raise MarketError(
                    f"migration.entrypoint script not found in plugin package: {tok!r}"
                )
            mig_script_found = True
            break
        if not mig_script_found:
            raise MarketError("migration.entrypoint must reference a script file in the plugin package")

    tests = manifest.get("tests") or ()
    if require_market_fields and not tests:
        raise MarketError("Market plugin.yaml must declare at least one self-test case")
    seen_ids: set[str] = set()
    for case in tests:
        cid = str(case["id"])
        if cid in seen_ids:
            raise MarketError(f"Duplicate test case id: {cid!r}")
        seen_ids.add(cid)
        norm_in = check_relative_path(str(case["in"]).rstrip("/"), "tests.in")
        norm_exp = check_relative_path(str(case["expected"]).rstrip("/"), "tests.expected")
        if norm_in not in dirs and not any(f.startswith(f"{norm_in}/") for f in files):
            raise MarketError(f"Test case {cid!r} input directory missing: {norm_in}")
        if not any(f.startswith(f"{norm_exp}/") for f in files):
            raise MarketError(f"Test case {cid!r} expected directory empty or missing: {norm_exp}")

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
            f"{device_id}: device package exceeds max entries "
            f"({len(rel_files)} > {MAX_DEVICE_PACKAGE_ENTRIES})"
        )
    total_bytes = sum(fp.stat().st_size for _, fp in rel_files)
    if total_bytes > MAX_DEVICE_ZIP_UNCOMPRESSED_BYTES:
        raise MarketError(
            f"{device_id}: device package uncompressed size exceeds limit "
            f"({total_bytes} > {MAX_DEVICE_ZIP_UNCOMPRESSED_BYTES} bytes)"
        )
    dest = Path(output_path)
    packed = _write_deterministic_zip(dest, rel_files)
    if packed["size_bytes"] > MAX_DEVICE_ZIP_COMPRESSED_BYTES:
        dest.unlink(missing_ok=True)
        raise MarketError(
            f"{device_id}: device ZIP compressed size exceeds limit "
            f"({packed['size_bytes']} > {MAX_DEVICE_ZIP_COMPRESSED_BYTES} bytes)"
        )
    return packed


def pack_plugin_package(
    source_dir: str | Path,
    *,
    output_path: str | Path,
    run_validate: bool = True,
    require_market_fields: bool = True,
    artifact_label: str | None = None,
) -> dict[str, Any]:
    src = Path(source_dir)
    label = artifact_label or str(src)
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
    if len(rel_files) > MAX_PLUGIN_ZIP_ENTRIES:
        raise MarketError(
            f"{label}: plugin ZIP exceeds max entries "
            f"({len(rel_files)} > {MAX_PLUGIN_ZIP_ENTRIES})"
        )
    total_bytes = sum(fp.stat().st_size for _, fp in rel_files)
    if total_bytes > MAX_PLUGIN_ZIP_UNCOMPRESSED_BYTES:
        raise MarketError(
            f"{label}: plugin ZIP uncompressed size exceeds limit "
            f"({total_bytes} > {MAX_PLUGIN_ZIP_UNCOMPRESSED_BYTES} bytes)"
        )
    packed = _write_deterministic_zip(dest, rel_files)
    if packed["size_bytes"] > MAX_PLUGIN_ZIP_COMPRESSED_BYTES:
        dest.unlink(missing_ok=True)
        raise MarketError(
            f"{label}: plugin ZIP compressed size exceeds limit "
            f"({packed['size_bytes']} > {MAX_PLUGIN_ZIP_COMPRESSED_BYTES} bytes)"
        )
    return packed


def package_market_artifact(
    *,
    kind: str,
    artifact_id: str,
    artifact_dir: Path,
    source_path: Path,
    output_path: Path,
    assemble_official_fn: Callable[[Path, Path], Path] | None = None,
) -> dict[str, Any]:
    """Single reusable artifact delivery packer shared by ``check_pr`` and ``build_index``."""
    if kind == "device_model":
        return pack_device_package(
            artifact_dir,
            device_id=artifact_id,
            output_path=output_path,
        )
    if source_path.is_dir():
        if assemble_official_fn is not None:
            with tempfile.TemporaryDirectory(prefix="pies-mkt-pack-") as tmp_pack:
                assembled = assemble_official_fn(artifact_dir, Path(tmp_pack) / "plugin")
                return pack_plugin_package(
                    assembled,
                    output_path=output_path,
                    run_validate=False,
                    require_market_fields=True,
                    artifact_label=artifact_id,
                )
        return pack_plugin_package(
            source_path,
            output_path=output_path,
            run_validate=False,
            require_market_fields=True,
            artifact_label=artifact_id,
        )
    raw_bytes = source_path.read_bytes()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(raw_bytes)
    return {
        "sha256": hashlib.sha256(raw_bytes).hexdigest(),
        "size_bytes": len(raw_bytes),
    }


def _validate_data_generator_csv(
    csv_path: Path, *, produces: list[str] | tuple[str, ...]
) -> None:
    import csv
    import math

    if not csv_path.is_file():
        raise MarketError("data_generator output missing output.csv")
    try:
        text = csv_path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise MarketError(f"data_generator output.csv is not valid UTF-8: {exc}") from exc

    lines = [ln for ln in text.splitlines() if ln.strip()]
    meta: dict[str, str] = {}
    units: dict[str, str] = {}
    header_idx: int | None = None
    for idx, line in enumerate(lines):
        if line.startswith("#"):
            body = line[1:].strip()
            if ":" not in body:
                continue
            key, val = body.split(":", 1)
            key = key.strip()
            val = val.strip()
            if key.startswith("unit."):
                units[key.removeprefix("unit.")] = val
            else:
                meta[key] = val
            continue
        header_idx = idx
        break

    if header_idx is None:
        raise MarketError("data_generator output.csv missing CSV header")
    header = [c.strip() for c in next(csv.reader([lines[header_idx]]))]
    data_lines = lines[header_idx + 1 :]
    if not data_lines:
        raise MarketError("data_generator output.csv must contain at least 1 data row")

    is_price = "ies.price-series@1.0.0" in produces
    if is_price:
        if meta.get("schema") != "ies.price-series" or meta.get("schema_version") != "1.0.0":
            raise MarketError("data_generator output.csv expected ies.price-series@1.0.0")
        if meta.get("resolution") not in ("15min", "30min", "1h"):
            raise MarketError(f"data_generator output.csv invalid resolution: {meta.get('resolution')!r}")
        if not meta.get("unit"):
            raise MarketError("data_generator output.csv missing '# unit:' metadata")
        if "dataset_id" in meta or "source_mode" in meta:
            raise MarketError("ies.price-series output.csv must not declare dataset_id or source_mode")
        if header != ["step", "price"]:
            raise MarketError(f"ies.price-series output.csv header must be ['step', 'price'], got {header!r}")
    else:
        if meta.get("schema") != "ies.device-data" or meta.get("schema_version") != "1.0.0":
            raise MarketError("data_generator output.csv expected ies.device-data@1.0.0")
        if not meta.get("dataset_id"):
            raise MarketError("data_generator output.csv missing '# dataset_id:' metadata")
        if meta.get("source_mode") not in ("data_full", "data_raw"):
            raise MarketError(f"data_generator output.csv invalid source_mode: {meta.get('source_mode')!r}")
        if meta.get("resolution") not in ("15min", "30min", "1h"):
            raise MarketError(f"data_generator output.csv invalid resolution: {meta.get('resolution')!r}")
        if len(header) < 2 or header[0] != "step":
            raise MarketError(f"ies.device-data output.csv invalid header: {header!r}")
        for col in header[1:]:
            if not units.get(col):
                raise MarketError(f"ies.device-data output.csv missing '# unit.{col}:' metadata")

    reader = csv.reader(data_lines)
    for expected_step, row in enumerate(reader):
        if len(row) != len(header):
            raise MarketError(f"data_generator output.csv row {expected_step} column count mismatch")
        try:
            step = int(row[0].strip())
        except ValueError as exc:
            raise MarketError(f"data_generator output.csv invalid step {row[0]!r}") from exc
        if step != expected_step:
            raise MarketError(f"data_generator output.csv non-contiguous step {step} != {expected_step}")
        for cell in row[1:]:
            try:
                val = float(cell.strip())
            except ValueError as exc:
                raise MarketError(f"data_generator output.csv non-numeric value {cell!r}") from exc
            if not math.isfinite(val):
                raise MarketError(f"data_generator output.csv non-finite value {cell!r}")


def validate_stage_outputs(
    kind: str,
    out_dir: str | Path,
    *,
    produces: list[str] | tuple[str, ...] = (),
) -> None:
    """Validate stage container output files against single-source contracts/schemas/."""
    out = Path(out_dir)
    if kind == "data_generator":
        _validate_data_generator_csv(out / "output.csv", produces=produces)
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
