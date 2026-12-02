"""Lightweight structural JSON Schema validator for market device models."""

from __future__ import annotations

from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from pies_market._common import MarketValidationError
from pies_market._contracts import (
    SafeYamlError,
    check_finite_json,
    load_contract_schema,
    load_safe_yaml,
    parse_artifact_id,
)

DEVICE_MODEL_SCHEMA = "ies.device-model"
DEVICE_MODEL_VERSION = "1.0.0"


@lru_cache(maxsize=1)
def _device_model_validator() -> Draft202012Validator:
    return Draft202012Validator(load_contract_schema("device-model-1.0.0.schema.json"))


def validate_device_model_mapping(
    data: Any,
    *,
    allow_user_namespace: bool = False,
) -> dict[str, Any]:
    """Validate structural JSON Schema and required fields of a device model mapping."""
    if not isinstance(data, Mapping):
        raise MarketValidationError("Device model must be a YAML mapping")
    doc = dict(data)
    check_finite_json(doc, "device_model")

    # Public market only accepts instantiated device models (never template models with `inputs`).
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
    return doc


def validate_device_model_file(
    path: str | Path,
    *,
    allow_user_namespace: bool = False,
) -> dict[str, Any]:
    """Read and structurally validate a standalone market `*.device.yaml` file."""
    target = Path(path)
    if not target.is_file():
        raise MarketValidationError(f"Device model file does not exist: {target}")
    try:
        raw = load_safe_yaml(target.read_text(encoding="utf-8"))
    except SafeYamlError as exc:
        raise MarketValidationError(f"Invalid YAML in {target.name}: {exc}") from exc
    return validate_device_model_mapping(raw, allow_user_namespace=allow_user_namespace)
