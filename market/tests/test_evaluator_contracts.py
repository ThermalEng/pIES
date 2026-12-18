"""Public manifest and index contracts for evaluator metadata and parameter bindings."""

from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from pies_market import build_market_index
from pies_market._contracts import load_contract_schema, load_plugin_manifest

MARKET_ROOT = Path(__file__).resolve().parents[1]
PLUGIN = Draft202012Validator(load_contract_schema("plugin-1.0.0.schema.json"))
LABEL = {"zh-CN": "电网排放", "en-US": "Grid emissions"}
INDICATOR = {"id": "carbon.grid", "label": LABEL, "unit": "tCO2"}
FACTOR = {"id": "grid", "label": LABEL, "value": 0.5703, "unit": "kgCO2/kWh"}
PRESET = {"id": "standard", "label": LABEL, "values": {"rate": 0.5703}}
PARAMETER_BRANCHES = ("direct", "items", "oneOf", "anyOf", "allOf", "$defs", "definitions")


@pytest.fixture(scope="module")
def manifests() -> dict[str, dict]:
    """Use one complete manifest per kind without pinning official release versions."""
    result = {}
    for slug in (
        "evaluator.sample_carbon",
        "algorithm.economic_dispatch",
        "generator.highs_milp",
        "solver.highs",
        "data_generator.resample",
    ):
        root = MARKET_ROOT / "artifacts" / "ies" / f"ies.{slug}"
        (path,) = root.glob("*/plugin/plugin.yaml")
        manifest = load_plugin_manifest(path, check_compat=False)
        result[manifest["kind"]] = manifest
    return result


def test_manifest_catalog_and_presets_by_kind(manifests: dict[str, dict]) -> None:
    params = {
        "type": "object",
        "additionalProperties": False,
        "properties": {"rate": {"type": "number", "unit": "kgCO2/kWh"}},
    }
    preset_kinds = {"evaluator", "algorithm"}
    for kind, manifest in manifests.items():
        base = {**manifest, "parameters_schema": params}
        PLUGIN.validate(base)
        for field, entry, allowed in (
            ("indicators", {**INDICATOR, "description": LABEL}, {"evaluator"}),
            ("factor_presets", {**FACTOR, "carrier": "electricity", "basis": LABEL}, preset_kinds),
            ("parameter_presets", {**PRESET, "description": LABEL}, preset_kinds),
        ):
            assert PLUGIN.is_valid({**base, field: [entry]}) == (kind in allowed), (kind, field)


@pytest.mark.parametrize(
    ("field", "entries"),
    [
        ("indicators", []),
        ("indicators", [{**INDICATOR, "enabled": True}]),
        ("indicators", [{**INDICATOR, "threshold": 1}]),
        ("indicators", [{**INDICATOR, "label": {"en_us": "Grid"}}]),
        ("indicators", [{"id": "total", "label": LABEL}]),
        ("factor_presets", [{**FACTOR, "value": True}]),
        ("factor_presets", [{**FACTOR, "unit": ""}]),
        ("parameter_presets", [{**PRESET, "values": []}]),
        ("parameter_presets", [{"id": "standard", "label": LABEL}]),
    ],
)
def test_invalid_evaluator_metadata(manifests: dict[str, dict], field: str, entries: list) -> None:
    errors = PLUGIN.iter_errors({**manifests["evaluator"], field: entries})
    assert any(error.path and error.path[0] == field for error in errors)


@pytest.mark.parametrize("kind", ["evaluator", "algorithm"])
def test_project_and_factor_annotations(manifests: dict[str, dict], kind: str) -> None:
    port = {
        "kind": "device_interface",
        "allowed_categories": ["boundary"],
        "allowed_asset_origins": ["existing"],
        "allowed_interface_types": ["out"],
        "allowed_carriers": ["electricity"],
        "unit_compatible_with": "kW",
        "unique_targets": True,
    }
    factor = {"port_field": "port", "product_unit_compatible_with": "tCO2"}
    properties = {
        "rate": {"type": "number", "unit": "kgCO2/kWh"},
        "device": {"project_reference": {"kind": "device"}},
        "port": {"project_reference": port},
        "factor": {"factor_reference": factor},
    }
    params = {"type": "object", "additionalProperties": False, "properties": properties}
    manifest = {**manifests[kind], "parameters_schema": params}
    PLUGIN.validate(manifest)
    factor["allowed_modes"] = ["data_repeat", "data_full", "price_series"]
    for aggregation in ("integrate_step", "sum_step"):
        factor["port_aggregation"] = aggregation
        PLUGIN.validate(manifest)
    for name, invalid in (
        ("rate", {"type": "number", "unit": ""}),
        ("rate", {"type": "number", "unit": 1}),
        ("port", {"project_reference": {"kind": "port"}}),
        ("port", {"project_reference": {**port, "allowed_interface_types": ["invalid"]}}),
        ("port", {"project_reference": {**port, "unique_targets": 1}}),
        ("factor", {"factor_reference": {"port_field": "port"}}),
        ("factor", {"factor_reference": {"product_unit_compatible_with": "tCO2"}}),
        ("factor", {"factor_reference": {**factor, "port_aggregation": "mean"}}),
        ("factor", {"factor_reference": {**factor, "allowed_modes": ["data_raw"]}}),
    ):
        bad = {**params, "properties": {**properties, name: invalid}}
        errors = PLUGIN.iter_errors({**manifest, "parameters_schema": bad})
        assert any(list(e.path)[:3] == ["parameters_schema", "properties", name] for e in errors), invalid


def _parameter_schema(branch: str, node: dict) -> dict:
    params = {"type": "object", "additionalProperties": False, "required": ["source"]}
    if branch in ("$defs", "definitions"):
        params[branch] = {"value": node}
        source = {"$ref": f"#/{branch}/value"}
    elif branch == "items":
        source = {"type": "array", "items": node}
    elif branch == "direct":
        source = node
    else:
        source = {branch: [node]}
    return {**params, "properties": {"source": source}}


@pytest.mark.parametrize("branch", PARAMETER_BRANCHES)
def test_binding_annotations_by_kind(manifests: dict[str, dict], branch: str) -> None:
    properties = {
        "port": {"project_reference": {"kind": "device_interface"}},
        "factor": {"factor_reference": {"port_field": "port", "product_unit_compatible_with": "tCO2"}},
        "rate": {"type": "number", "unit": "kgCO2/kWh"},
        "disabled": False,
    }
    binding = {"type": "object", "additionalProperties": False, "properties": properties}
    params = _parameter_schema(branch, binding)
    for kind, base in manifests.items():
        manifest = {**base, "parameters_schema": params}
        if kind in {"evaluator", "algorithm"}:
            PLUGIN.validate(manifest)
        else:
            assert {e.path[-1] for e in PLUGIN.iter_errors(manifest)} == {"port", "factor"}, kind


@pytest.mark.parametrize("branch", PARAMETER_BRANCHES)
def test_raw_column_mode_is_reserved_for_data_generators(manifests: dict[str, dict], branch: str) -> None:
    reference = {"kind": "dataset_column"}
    column = {
        "type": "object",
        "additionalProperties": False,
        "required": ["dataset_id", "column"],
        "properties": {"dataset_id": {"type": "integer", "minimum": 1}, "column": {"type": "string"}},
        "data_reference": reference,
    }
    params = _parameter_schema(branch, column)
    for modes in (
        None,
        ["data_repeat", "data_full", "price_series"],
        ["data_raw"],
        ["data_repeat", "data_raw"],
    ):
        if modes is not None:
            reference["allowed_modes"] = modes
        for kind, base in manifests.items():
            manifest = {**base, "parameters_schema": params}
            if modes and "data_raw" in modes and kind != "data_generator":
                errors = PLUGIN.iter_errors(manifest)
                assert any(e.instance == "data_raw" and "allowed_modes" in e.path for e in errors), kind
            else:
                PLUGIN.validate(manifest)

    # data_generator relies on the general annotation schema even inside definitions.
    reference["allowed_modes"] = ["unknown"]
    errors = PLUGIN.iter_errors({**manifests["data_generator"], "parameters_schema": params})
    assert any(e.instance == "unknown" and "allowed_modes" in e.path for e in errors)


def test_market_indicator_summary_uses_index_locales_and_evaluator_kind(tmp_path: Path) -> None:
    validator = Draft202012Validator(load_contract_schema("market-index-1.0.0.schema.json"))
    index = build_market_index(MARKET_ROOT, tmp_path / "dist", generated_at="2026-12-18T00:00:00Z")
    summary = {**INDICATOR, "label": {"zh_cn": "电网排放", "en_us": "Grid emissions"}}
    by_kind = {entry["kind"]: entry for entry in index["artifacts"]}
    validator.validate(index)
    for kind, entry in by_kind.items():
        doc = {**index, "artifacts": [{**entry, "indicators": [summary]}]}
        assert validator.is_valid(doc) == (kind == "evaluator"), kind
    for invalid in ([], [INDICATOR], [{**summary, "label": {}}], [{**summary, "description": LABEL}]):
        entry = {**by_kind["evaluator"], "indicators": invalid}
        assert not validator.is_valid({**index, "artifacts": [entry]}), invalid
