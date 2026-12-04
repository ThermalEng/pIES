"""Self-contained YAML, JSON Schema, identity, email normalization, and archive preflight helpers."""

from __future__ import annotations

import json
import math
import os
import re
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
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


def validate_device_model_mapping(
    data: Any,
    *,
    allow_user_namespace: bool = False,
) -> dict[str, Any]:
    """Validate structural JSON Schema and required fields of a standalone `.device.yaml` mapping."""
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
    return doc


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
    expected_ext = ".device.yaml" if doc["kind"] == "device_model" else ".algorithm.zip"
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
