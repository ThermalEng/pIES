"""Shared YAML loading and market validation error types (zero backend/SDK deps)."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from pies_market._contracts import (
    MarketError,
    SafeYamlError,
    check_finite_json,
    load_safe_yaml,
)


class MarketValidationError(MarketError):
    """Raised when market registry, device model, plugin artifact, or metadata fails validation."""


def load_strict_yaml(path: str | Path, *, label: str = "yaml") -> Mapping[str, Any]:
    """Load a YAML mapping file via strict safe YAML loader with finite-number validation."""
    target = Path(path)
    if not target.is_file():
        raise MarketValidationError(f"Missing required {label} file: {target}")
    raw_text = target.read_text(encoding="utf-8")
    try:
        loaded = load_safe_yaml(raw_text)
    except SafeYamlError as exc:
        raise MarketValidationError(f"Invalid YAML in {target.name}: {exc}") from exc
    if not isinstance(loaded, Mapping):
        raise MarketValidationError(f"{target.name} must contain a single YAML mapping")
    data = dict(loaded)
    check_finite_json(data, label)
    return data
