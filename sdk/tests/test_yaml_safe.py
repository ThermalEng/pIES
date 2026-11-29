"""Tests for YAML 1.2 safe-subset parser and serializer."""

from __future__ import annotations

import pytest

from pies_sdk.errors import SafeYamlError
from pies_sdk.yaml_safe import dump_safe_yaml, load_safe_yaml


def test_parse_and_roundtrip_safe_yaml() -> None:
    doc = {
        "schema": "ies.algorithm-plugin",
        "schema_version": "1.0.0",
        "entrypoint": "main:solve",
        "compatibility": {"pies": ">=1.2.0,<2.0.0"},
        "flags": [True, False, None, 42, 3.14],
        "nested": [{"id": "a", "items": [1, 2]}, {"id": "b", "items": []}],
        "empty_map": {},
    }
    dumped = dump_safe_yaml(doc)
    assert "\t" not in dumped
    assert "&" not in dumped
    assert "*" not in dumped
    assert load_safe_yaml(dumped) == doc
    digit_doc = {"octal_like_8": "0008", "octal_like_9": "0009", "signed": "+008", "sci": "1e-6"}
    dumped_digits = dump_safe_yaml(digit_doc)
    assert "'0008'" in dumped_digits
    assert "'0009'" in dumped_digits
    assert "'+008'" in dumped_digits
    assert "'1e-6'" in dumped_digits
    assert load_safe_yaml(dumped_digits) == digit_doc

    # YAML 1.2 Core scalar resolution: 'on' stays str, '012' is decimal 12, '1e-6' is float, dates stay str
    core_parsed = load_safe_yaml("mode: on\ncount: 012\ntol: 1e-6\ndate: 2026-11-28\n")
    assert core_parsed == {"mode": "on", "count": 12, "tol": 1e-6, "date": "2026-11-28"}
    assert isinstance(core_parsed["mode"], str)
    assert isinstance(core_parsed["tol"], float)
    assert isinstance(core_parsed["date"], str)


def test_unquoted_colon_in_scalar_preserved() -> None:
    yaml_text = """
entrypoint: main:solve
url_list:
  - https://example.com/a:b
  - main:solve
"""
    parsed = load_safe_yaml(yaml_text)
    assert parsed == {
        "entrypoint": "main:solve",
        "url_list": ["https://example.com/a:b", "main:solve"],
    }


def test_flow_mapping_quoted_colon_and_unicode_escapes() -> None:
    yaml_text = r'''
schema_inline: {"type":"object","additionalProperties":false,"items":["\u4e2d\u6587","\x41","\U0001F600"]}
'''
    parsed = load_safe_yaml(yaml_text)
    assert parsed == {
        "schema_inline": {
            "type": "object",
            "additionalProperties": False,
            "items": ["中文", "A", "😀"],
        }
    }
    with pytest.raises(SafeYamlError, match="escape"):
        load_safe_yaml('bad: "\\u12ZZ"\n')


@pytest.mark.parametrize(
    ("bad_yaml", "match"),
    [
        ("a:\n\tb: 1\n", r"\\t"),
        ("a: !custom 1\n", "tag"),
        ("a: 1\n---\nb: 2\n", "document"),
        ("a: .nan\n", "Non-finite"),
        ("a: .inf\n", "Non-finite"),
        ("a: -.inf\n", "Non-finite"),
        ("a: 1\na: 2\n", "Duplicate"),
        ("a: &x 1\n", "anchor"),
        ("a: 1\nb: *x\n", "alias"),
        ("a: {x: 1}\n<<: {y: 2}\n", "merge"),
    ],
)
def test_rejects_unsafe_yaml_constructs(bad_yaml: str, match: str) -> None:
    with pytest.raises(SafeYamlError, match=match):
        load_safe_yaml(bad_yaml)
