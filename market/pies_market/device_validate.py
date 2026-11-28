"""Lightweight structural JSON Schema validator for market device models."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from pies_sdk import check_finite_json, load_safe_yaml, parse_artifact_id
from pies_sdk.errors import SafeYamlError

from pies_market._common import MarketValidationError

DEVICE_MODEL_SCHEMA = "ies.device-model"
DEVICE_MODEL_VERSION = "1.0.0"

_VALID_RANGE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["minimum", "maximum"],
    "properties": {
        "minimum": {"type": ["number", "null", "object"]},
        "maximum": {"type": ["number", "null", "object"]},
    },
}

_DEVICE_MODEL_JSON_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "additionalProperties": False,
    "required": ["schema", "schema_version", "device", "properties", "interfaces", "equations"],
    "properties": {
        "schema": {"const": DEVICE_MODEL_SCHEMA},
        "schema_version": {"const": DEVICE_MODEL_VERSION},
        "device": {
            "type": "object",
            "additionalProperties": False,
            "required": ["id", "names"],
            "properties": {
                "id": {"type": "string", "minLength": 1},
                "names": {
                    "type": "object",
                    "minProperties": 1,
                    "additionalProperties": {"type": "string", "minLength": 1},
                },
                "category": {"type": "string", "minLength": 1},
                "description": {"type": "string"},
                "extensions": {"type": "object"},
            },
        },
        "properties": {
            "type": "object",
            "additionalProperties": {
                "type": "object",
                "additionalProperties": False,
                "required": ["value", "unit"],
                "properties": {
                    "value": {"type": ["number", "string", "boolean"]},
                    "unit": {"type": "string", "minLength": 1},
                    "valid_range": _VALID_RANGE_SCHEMA,
                    "description": {"type": "string"},
                },
            },
        },
        "interfaces": {
            "type": "object",
            "additionalProperties": {
                "type": "object",
                "additionalProperties": False,
                "required": ["carrier", "unit", "valid_range"],
                "properties": {
                    "type": {"enum": ["in", "out", "bidirectional", "predefined", "blind"]},
                    "carrier": {"type": "string", "minLength": 1},
                    "unit": {"type": "string", "minLength": 1},
                    "valid_range": _VALID_RANGE_SCHEMA,
                    "description": {"type": "string"},
                },
            },
        },
        "equations": {
            "type": "object",
            "additionalProperties": False,
            "required": ["variables", "relations"],
            "properties": {
                "variables": {
                    "type": "object",
                    "additionalProperties": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["unit"],
                        "properties": {
                            "unit": {"type": "string", "minLength": 1},
                            "valid_range": _VALID_RANGE_SCHEMA,
                            "initial": {"type": "object"},
                            "description": {"type": "string"},
                        },
                    },
                },
                "relations": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["id", "expression"],
                        "properties": {
                            "id": {"type": "string", "minLength": 1},
                            "expression": {"type": "string", "minLength": 1},
                            "description": {"type": "string"},
                        },
                    },
                },
            },
        },
    },
}

_VALIDATOR = Draft202012Validator(_DEVICE_MODEL_JSON_SCHEMA)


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

    errors = sorted(_VALIDATOR.iter_errors(doc), key=lambda exc: list(exc.absolute_path))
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
