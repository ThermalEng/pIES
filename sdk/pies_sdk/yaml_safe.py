"""PyYAML-backed safe YAML 1.2 Core loader and dumper."""

from __future__ import annotations

import math
import re
from typing import Any

import yaml

from pies_sdk.errors import SafeYamlError

_YAML12_BOOL_RE = re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$")
_YAML12_INT_RE = re.compile(r"^(?:[-+]?[0-9]+|0o[0-7]+|0x[0-9a-fA-F]+)$")
_YAML12_FLOAT_RE = re.compile(
    r"^(?:[-+]?(?:\.[0-9]+(?:[eE][-+]?[0-9]+)?|[0-9]+\.[0-9]*(?:[eE][-+]?[0-9]+)?|[0-9]+[eE][-+]?[0-9]+)|[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN))$"
)
_YAML12_NULL_RE = re.compile(r"^(?:~|null|Null|NULL|)$")


def _extract_mark_line(mark: Any) -> int | None:
    line = getattr(mark, "line", None)
    return int(line) + 1 if isinstance(line, int) else None


class _Yaml12SafeLoader(yaml.SafeLoader):
    """SafeLoader configured with YAML 1.2 Core scalars and safe-subset restrictions."""

    yaml_implicit_resolvers: dict[str, list[tuple[str, re.Pattern[str]]]] = {}

    def compose_node(self, parent: yaml.Node | None, index: Any) -> yaml.Node:
        event = self.peek_event()
        if isinstance(event, yaml.AliasEvent):
            raise SafeYamlError("YAML aliases are forbidden", line=_extract_mark_line(event.start_mark))
        if getattr(event, "anchor", None) is not None:
            raise SafeYamlError("YAML anchors are forbidden", line=_extract_mark_line(event.start_mark))
        return super().compose_node(parent, index)

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
        if not isinstance(node, yaml.MappingNode):
            raise yaml.constructor.ConstructorError(
                None, None, f"expected a mapping node, but found {node.id}", node.start_mark
            )
        seen_keys: set[Any] = set()
        for key_node, _ in node.value:
            if key_node.tag == "tag:yaml.org,2002:merge" or (
                isinstance(key_node, yaml.ScalarNode) and key_node.style is None and key_node.value == "<<"
            ):
                raise SafeYamlError(
                    "YAML merge key '<<' is forbidden",
                    line=_extract_mark_line(key_node.start_mark),
                )
            key = self.construct_object(key_node, deep=deep)
            try:
                is_dup = key in seen_keys
            except TypeError as exc:
                raise SafeYamlError(
                    f"Unhashable YAML mapping key: {key!r}",
                    line=_extract_mark_line(key_node.start_mark),
                ) from exc
            if is_dup:
                raise SafeYamlError(
                    f"Duplicate YAML key: {key!r}",
                    line=_extract_mark_line(key_node.start_mark),
                )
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
    """Parse YAML text via YAML 1.2 Core ``SafeLoader`` and reject non-finite floats."""
    if not isinstance(text, str):
        raise TypeError("YAML input must be a str")
    try:
        loaded = yaml.load(text, Loader=_Yaml12SafeLoader)
    except yaml.YAMLError as exc:
        raise SafeYamlError(str(exc), line=_extract_line(exc)) from exc
    _ensure_finite(loaded)
    return loaded


class _Yaml12SafeDumper(yaml.SafeDumper):
    """SafeDumper that keeps YAML 1.2 Core scalar-looking strings quoted."""


def _represent_str(dumper: yaml.SafeDumper, data: str) -> yaml.ScalarNode:
    if (
        _YAML12_INT_RE.match(data)
        or _YAML12_FLOAT_RE.match(data)
        or _YAML12_BOOL_RE.match(data)
        or (data and _YAML12_NULL_RE.match(data))
    ):
        return dumper.represent_scalar("tag:yaml.org,2002:str", data, style="'")
    return dumper.represent_str(data)


_Yaml12SafeDumper.add_representer(str, _represent_str)


def dump_safe_yaml(value: Any) -> str:
    """Serialize a Python value via YAML 1.2-compatible ``SafeDumper``."""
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
