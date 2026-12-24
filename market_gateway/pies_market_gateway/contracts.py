"""Self-contained YAML, JSON Schema, identity, email normalization, and archive preflight helpers."""

from __future__ import annotations

import json
import re
import stat
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import Any

from contracts import SCHEMAS_DIR
from contracts import public_format as fmt
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

PUBLISHERS_SCHEMA = "ies.publishers"
PUBLISHERS_VERSION = "1.0.0"

MARKET_SUBMISSION_SCHEMA = "ies.market-submission"
MARKET_SUBMISSION_VERSION = "1.0.0"

PLUGIN_SCHEMA = "ies.algorithm-plugin"
PLUGIN_SCHEMA_VERSION = "1.0.0"
PLUGIN_KINDS: tuple[str, ...] = ("data_generator", "generator", "solver", "evaluator", "algorithm")

ARTIFACT_KIND_TYPES: Mapping[str, str] = MappingProxyType(
    {
        "device_model": "device",
        "data_generator": "data_generator",
        "generator": "generator",
        "solver": "solver",
        "evaluator": "evaluator",
        "algorithm": "algorithm",
    }
)
RESERVED_PUBLISHERS: frozenset[str] = frozenset({"ies", "user", "admin", "system", "official"})
FORBIDDEN_REGISTRY_PUBLISHERS: frozenset[str] = frozenset({"user", "admin", "system", "official"})

_SEGMENT_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_PUBLIC_NAMESPACE_RE = re.compile(r"^[0-9a-hjkmnp-tv-z]{12}$")
_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")
_FORBIDDEN_FILENAMES = frozenset({"dockerfile", ".dockerignore"})
_DEVICE_DOC_NAMES = frozenset(
    {"README.md", "README.zh-CN.md", "CHANGELOG.md", "CHANGELOG.zh-CN.md"}
)
_MEDIA_EXTS = frozenset({".svg", ".png", ".jpg", ".jpeg", ".webp"})
MAX_DEVICE_ZIP_ENTRIES = fmt.MAX_DEVICE_ZIP_ENTRIES
MAX_DEVICE_ZIP_UNCOMPRESSED_BYTES = fmt.MAX_DEVICE_ZIP_UNCOMPRESSED_BYTES
MAX_PLUGIN_ZIP_COMPRESSED_BYTES = fmt.MAX_PLUGIN_ZIP_COMPRESSED_BYTES
MAX_PLUGIN_ZIP_ENTRIES = fmt.MAX_PLUGIN_ZIP_ENTRIES
MAX_PLUGIN_ZIP_UNCOMPRESSED_BYTES = fmt.MAX_PLUGIN_ZIP_UNCOMPRESSED_BYTES
_MAX_MEDIA_FILES = fmt.MAX_ARTIFACT_MEDIA_FILES
_MAX_MEDIA_FILE_BYTES = fmt.MAX_ARTIFACT_MEDIA_FILE_BYTES
_MAX_DOC_BYTES = fmt.MAX_ARTIFACT_DOC_BYTES
_MAX_ZIP_ENTRIES = fmt.MAX_DEVICE_ZIP_ENTRIES


class GatewayValidationError(Exception):
    """Raised when submission input, manifest, schema, or token validation fails."""


class GatewayPayloadTooLargeError(GatewayValidationError):
    """Raised when a submitted ZIP exceeds expanded uncompressed byte limits (HTTP 413)."""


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


@lru_cache(maxsize=16)
def load_contract_schema(filename: str) -> dict[str, Any]:
    path = SCHEMAS_DIR / filename
    if not path.is_file():
        raise GatewayValidationError(f"Contract schema missing: {filename}")
    return json.loads(path.read_text(encoding="utf-8"))


def check_finite_json(value: Any, label: str = "json") -> None:
    try:
        fmt.check_finite_json(value, label)
    except fmt.PublicFormatError as exc:
        raise GatewayValidationError(str(exc)) from exc


def load_safe_yaml(text: str) -> Any:
    try:
        loaded = fmt.load_safe_yaml(text)
    except fmt.SafeYamlError as exc:
        raise GatewayValidationError(f"Invalid YAML syntax: {exc}") from exc
    check_finite_json(loaded, "yaml")
    return loaded


def check_relative_path(raw: Any, label: str = "path") -> str:
    if not isinstance(raw, str) or not raw:
        raise GatewayValidationError(f"{label} must be a non-empty relative path")
    if _DRIVE_PREFIX_RE.match(raw):
        raise GatewayValidationError(f"Unsafe {label}: {raw!r}")
    try:
        return fmt.check_relative_path(raw, label)
    except fmt.PublicFormatError as exc:
        raise GatewayValidationError(f"Unsafe {label}: {raw!r}") from exc


def parse_semver(version: str) -> tuple[int, int, int]:
    try:
        return fmt.parse_semver(version)
    except fmt.PublicFormatError as exc:
        raise GatewayValidationError(str(exc)) from exc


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
    try:
        fmt.parse_version_constraint_clauses(expr, target_name="pies")
    except fmt.PublicFormatError as exc:
        raise GatewayValidationError(f"Invalid {label}.pies constraint: {exc}") from exc
    return {"pies": expr.strip()}


def normalize_email(email: str) -> str:
    """Validate and canonicalize an email address to lowercase trimmed form."""
    if isinstance(email, str) and any(ord(ch) < 32 for ch in email.strip()):
        raise GatewayValidationError("Email contains invalid whitespace or control characters")
    try:
        return fmt.normalize_email(email)
    except fmt.PublicFormatError as exc:
        raise GatewayValidationError(str(exc)) from exc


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
        fmt.validate_safe_svg(raw_bytes, label=label)
    except fmt.PublicFormatError as exc:
        raise GatewayValidationError(str(exc)) from exc


def _validate_bundled_csv_preflight(bundled_files: Mapping[str, bytes] | None) -> None:
    """Format-only preflight on bundled `data/*.csv` schema headers."""
    for rel_path, raw_bytes in sorted((bundled_files or {}).items()):
        try:
            fmt.check_bundled_csv_schema_header(raw_bytes, label=rel_path)
        except fmt.PublicFormatError as exc:
            raise GatewayValidationError(str(exc)) from exc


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
    _validate_bundled_csv_preflight(bundled_files)
    return doc


def validate_device_zip_preflight(
    zip_path: Path,
    *,
    allow_user_namespace: bool = False,
    max_expanded_bytes: int | None = None,
) -> GatewayDevicePackage:
    """Read-only single-pass preflight validation of a submitted `*.device.zip` archive."""
    expanded_limit = (
        MAX_DEVICE_ZIP_UNCOMPRESSED_BYTES
        if max_expanded_bytes is None
        else min(max_expanded_bytes, MAX_DEVICE_ZIP_UNCOMPRESSED_BYTES)
    )
    try:
        zf = zipfile.ZipFile(zip_path, "r")
    except (OSError, zipfile.BadZipFile) as exc:
        raise GatewayValidationError(f"Invalid device ZIP archive: {exc}") from exc

    entries: dict[str, bytes] = {}
    with zf:
        all_infos = zf.infolist()
        file_infos = [info for info in all_infos if not info.is_dir()]
        if len(file_infos) > _MAX_ZIP_ENTRIES:
            raise GatewayValidationError(f"Device ZIP exceeds max entry count ({_MAX_ZIP_ENTRIES})")
        total_uncompressed = 0
        for info in all_infos:
            name = info.filename
            if "\\" in name or name.startswith("/") or ".." in name.split("/"):
                raise GatewayValidationError(f"Unsafe path in ZIP archive: {name!r}")
            if info.file_size < 0:
                raise GatewayValidationError(f"Negative ZIP entry size: {name!r}")
            if info.is_dir():
                continue
            if info.file_size > expanded_limit:
                raise GatewayPayloadTooLargeError(
                    f"ZIP entry {name!r} expanded size exceeds limit ({expanded_limit})"
                )
            total_uncompressed += info.file_size
            if total_uncompressed > expanded_limit:
                raise GatewayPayloadTooLargeError(
                    f"ZIP total uncompressed size exceeds limit ({expanded_limit})"
                )
            mode = (info.external_attr >> 16) & 0o170000
            if mode == stat.S_IFLNK:
                raise GatewayValidationError(f"Symlink forbidden in device ZIP: {name!r}")
            clean_rel = _check_archive_entry_name(name)
            if clean_rel in entries:
                raise GatewayValidationError(f"Duplicate entry in device ZIP: {clean_rel!r}")
            entries[clean_rel] = zf.read(name)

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
    if _DRIVE_PREFIX_RE.match(rel_posix):
        raise GatewayValidationError(f"Unsafe archive entry path: {rel_posix!r}")
    try:
        clean_rel = fmt.check_archive_entry_name(rel_posix)
    except fmt.PublicFormatError as exc:
        raise GatewayValidationError(str(exc)) from exc
    if PurePosixPath(clean_rel).name.lower() in _FORBIDDEN_FILENAMES:
        raise GatewayValidationError(f"Forbidden file in submission archive: {clean_rel!r}")
    return clean_rel


def validate_plugin_zip_preflight(
    zip_path: Path,
    *,
    max_expanded_bytes: int | None = None,
) -> tuple[GatewayPluginManifest, bytes | None]:
    """Read-only single-pass preflight validation of a submitted `*.algorithm.zip` archive."""
    expanded_limit = (
        MAX_PLUGIN_ZIP_UNCOMPRESSED_BYTES
        if max_expanded_bytes is None
        else min(max_expanded_bytes, MAX_PLUGIN_ZIP_UNCOMPRESSED_BYTES)
    )
    try:
        zf = zipfile.ZipFile(zip_path, "r")
    except (OSError, zipfile.BadZipFile) as exc:
        raise GatewayValidationError(f"Invalid plugin ZIP archive: {exc}") from exc

    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_PLUGIN_ZIP_ENTRIES:
            raise GatewayValidationError(
                f"Plugin ZIP exceeds max entry count ({MAX_PLUGIN_ZIP_ENTRIES}): {len(infos)}"
            )
        file_entries: set[str] = set()
        dir_prefixes: set[str] = set()
        total_uncompressed = 0
        for info in infos:
            name = info.filename
            if "\\" in name or name.startswith("/") or ".." in name.split("/"):
                raise GatewayValidationError(f"Unsafe path in ZIP archive: {name!r}")
            if info.file_size < 0:
                raise GatewayValidationError(f"Negative ZIP entry size: {name!r}")
            if not info.is_dir():
                if info.file_size > expanded_limit:
                    raise GatewayPayloadTooLargeError(
                        f"ZIP entry {name!r} expanded size exceeds limit ({expanded_limit})"
                    )
                total_uncompressed += info.file_size
                if total_uncompressed > expanded_limit:
                    raise GatewayPayloadTooLargeError(
                        f"Plugin ZIP exceeds max uncompressed size ({expanded_limit} bytes)"
                    )
            if info.is_dir() and name.rstrip("/") in {"", "."}:
                continue
            clean_rel = _check_archive_entry_name(name.rstrip("/"))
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

        seen_ind: set[str] = set()
        for idx, item in enumerate(data.get("indicators") or ()):
            ind_id = str(item["id"])
            if ind_id in seen_ind:
                raise GatewayValidationError(f"Duplicate indicator id in indicators[{idx}]: {ind_id!r}")
            seen_ind.add(ind_id)
            try:
                fmt.parse_public_unit_tokens(str(item.get("unit") or "").strip())
            except fmt.PublicFormatError as exc:
                raise GatewayValidationError(f"Invalid unit in indicators[{idx}]: {exc}") from exc

        seen_fp: set[str] = set()
        for idx, item in enumerate(data.get("factor_presets") or ()):
            fp_id = str(item["id"])
            if fp_id in seen_fp:
                raise GatewayValidationError(
                    f"Duplicate factor_preset id in factor_presets[{idx}]: {fp_id!r}"
                )
            seen_fp.add(fp_id)
            try:
                fmt.parse_public_unit_tokens(str(item.get("unit") or "").strip())
            except fmt.PublicFormatError as exc:
                raise GatewayValidationError(f"Invalid unit in factor_presets[{idx}]: {exc}") from exc

        seen_pp: set[str] = set()
        param_validator = Draft202012Validator(params_schema)
        for idx, item in enumerate(data.get("parameter_presets") or ()):
            pp_id = str(item["id"])
            if pp_id in seen_pp:
                raise GatewayValidationError(
                    f"Duplicate parameter_preset id in parameter_presets[{idx}]: {pp_id!r}"
                )
            seen_pp.add(pp_id)
            errs = sorted(param_validator.iter_errors(item["values"]), key=lambda e: list(e.absolute_path))
            if errs:
                first = errs[0]
                loc = "/".join(str(p) for p in first.absolute_path) or "<root>"
                raise GatewayValidationError(
                    f"parameter_presets[{idx}].values invalid [{loc}]: {first.message}"
                )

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
    return fmt.submission_version_label(submission)
