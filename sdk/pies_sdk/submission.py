"""Market publisher digest and submission schema helpers (zero plaintext emails)."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from pies_sdk.contracts import check_finite_json, check_relative_path
from pies_sdk.errors import PluginValidationError
from pies_sdk.market import RESERVED_PUBLISHERS, parse_artifact_id

PUBLISHERS_SCHEMA = "ies.publishers"
PUBLISHERS_VERSION = "1.0.0"

MARKET_SUBMISSION_SCHEMA = "ies.market-submission"
MARKET_SUBMISSION_VERSION = "1.0.0"

_PUBLISHERS_SCHEMA_PATH = Path(__file__).parent / "schema" / "publishers-1.0.0.schema.json"
_SUBMISSION_SCHEMA_PATH = (
    Path(__file__).parent / "schema" / "market-submission-1.0.0.schema.json"
)
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def load_publishers_schema() -> dict[str, Any]:
    """Load the bundled Draft 2020-12 JSON Schema for ies.publishers@1.0.0."""
    return json.loads(_PUBLISHERS_SCHEMA_PATH.read_text(encoding="utf-8"))


def load_market_submission_schema() -> dict[str, Any]:
    """Load the bundled Draft 2020-12 JSON Schema for ies.market-submission@1.0.0."""
    return json.loads(_SUBMISSION_SCHEMA_PATH.read_text(encoding="utf-8"))


def _require_secret_bytes(hmac_secret: str | bytes) -> bytes:
    if isinstance(hmac_secret, str):
        raw = hmac_secret.encode("utf-8")
    elif isinstance(hmac_secret, (bytes, bytearray)):
        raw = bytes(hmac_secret)
    else:
        raise TypeError("hmac_secret must be str or bytes")
    if not raw:
        raise PluginValidationError("hmac_secret must not be empty")
    return raw


def normalize_email(email: str) -> str:
    """Validate and canonicalize an email address for digest hashing."""
    if not isinstance(email, str):
        raise PluginValidationError("Email must be a string")
    cleaned = email.strip().lower()
    if not cleaned or any(ch.isspace() or ord(ch) < 32 for ch in cleaned):
        raise PluginValidationError("Email contains invalid whitespace or control characters")
    if not _EMAIL_RE.fullmatch(cleaned):
        raise PluginValidationError(f"Invalid email format: {email!r}")
    return cleaned


def compute_publisher_email_digest(email: str, *, hmac_secret: str | bytes) -> str:
    """Compute HMAC-SHA256 hex digest of a normalized email without retaining plaintext."""
    secret = _require_secret_bytes(hmac_secret)
    normalized = normalize_email(email)
    return hmac.new(secret, normalized.encode("utf-8"), hashlib.sha256).hexdigest()


def validate_publishers_registry(data: Mapping[str, Any]) -> dict[str, Any]:
    """Validate an ies.publishers@1.0.0 mapping."""
    if not isinstance(data, Mapping):
        raise PluginValidationError("Publishers registry must be a mapping")
    check_finite_json(data, "publishers")

    validator = Draft202012Validator(load_publishers_schema())
    errors = sorted(validator.iter_errors(dict(data)), key=lambda e: list(e.absolute_path))
    if errors:
        first = errors[0]
        loc = "/".join(str(p) for p in first.absolute_path) or "<root>"
        raise PluginValidationError(f"Publishers registry invalid [{loc}]: {first.message}")

    for pub in data["publishers"]:
        if pub in RESERVED_PUBLISHERS:
            raise PluginValidationError(f"Reserved publisher prefix {pub!r} cannot be registered")
    return dict(data)


def validate_market_submission(data: Mapping[str, Any]) -> dict[str, Any]:
    """Validate an ies.market-submission@1.0.0 payload, explicitly forbidding plaintext emails."""
    if not isinstance(data, Mapping):
        raise PluginValidationError("Market submission must be a JSON object")
    if "email" in data:
        raise PluginValidationError("Market submission explicitly forbids plaintext 'email'")
    check_finite_json(data, "market_submission")

    validator = Draft202012Validator(load_market_submission_schema())
    errors = sorted(validator.iter_errors(dict(data)), key=lambda e: list(e.absolute_path))
    if errors:
        first = errors[0]
        loc = "/".join(str(p) for p in first.absolute_path) or "<root>"
        raise PluginValidationError(f"Market submission invalid [{loc}]: {first.message}")

    parsed = parse_artifact_id(data["artifact_id"], kind=data["kind"], allow_user_namespace=False)
    if data["publisher"] != parsed.publisher:
        raise PluginValidationError(
            f"Submission publisher {data['publisher']!r} does not match artifact_id {data['artifact_id']!r}"
        )
    filename = check_relative_path(data["package_filename"], "package_filename")
    if "/" in filename:
        raise PluginValidationError("package_filename must be a basename without directory separators")
    expected_ext = ".device.yaml" if data["kind"] == "device_model" else ".algorithm.zip"
    if not filename.endswith(expected_ext):
        raise PluginValidationError(
            f"package_filename {filename!r} must end with {expected_ext!r} for kind {data['kind']!r}"
        )
    return dict(data)
