"""PyYAML-backed safe YAML loading and dumping helpers."""

from __future__ import annotations

import math
from typing import Any

import yaml

from pies_sdk.errors import SafeYamlError


def _extract_line(exc: yaml.YAMLError) -> int | None:
    mark = getattr(exc, "problem_mark", None)
    if mark is None:
        return None
    line = getattr(mark, "line", None)
    return int(line) + 1 if isinstance(line, int) else None


def _ensure_finite(value: Any) -> None:
    if isinstance(value, float) and not math.isfinite(value):
        raise SafeYamlError("Non-finite float is not allowed in YAML")
    if isinstance(value, dict):
        for item_key, item_val in value.items():
            _ensure_finite(item_key)
            _ensure_finite(item_val)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _ensure_finite(item)


def load_safe_yaml(text: str) -> Any:
    """Parse YAML text via ``yaml.safe_load`` and reject non-finite floats."""
    if not isinstance(text, str):
        raise TypeError("YAML input must be a str")
    try:
        loaded = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise SafeYamlError(str(exc), line=_extract_line(exc)) from exc
    _ensure_finite(loaded)
    return loaded


class _Yaml12SafeDumper(yaml.SafeDumper):
    """YAML 1.1 dumper that keeps YAML 1.2 integer-looking strings quoted."""


def _represent_str(dumper: yaml.SafeDumper, data: str) -> yaml.ScalarNode:
    stripped = data[1:] if data[:1] in ("+", "-") else data
    if stripped and stripped.isascii() and stripped.isdigit():
        return dumper.represent_scalar("tag:yaml.org,2002:str", data, style="'")
    return dumper.represent_str(data)


_Yaml12SafeDumper.add_representer(str, _represent_str)


def dump_safe_yaml(value: Any) -> str:
    """Serialize a Python value via ``yaml.safe_dump``."""
    _ensure_finite(value)
    try:
        return yaml.dump(value, Dumper=_Yaml12SafeDumper, sort_keys=False, allow_unicode=True)
    except yaml.YAMLError as exc:
        raise SafeYamlError(str(exc), line=_extract_line(exc)) from exc


__all__ = [
    "SafeYamlError",
    "dump_safe_yaml",
    "load_safe_yaml",
]
