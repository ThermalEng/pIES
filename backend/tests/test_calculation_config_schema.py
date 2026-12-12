"""Public calculation configuration, including its frozen task representation."""

from __future__ import annotations

import json
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from iesplan.computation import (
    CalculationConfig,
    load_calculation_config_schema,
    parse_calculation_config_json,
    validate_calculation_config,
)

SAMPLES = Path(__file__).parent.parent / "iesplan" / "computation" / "samples" / "calculation-config"
PUBLISHED_INVALID = SAMPLES / "invalid" / "1.0"
FIXTURES = Path(__file__).parent / "fixtures" / "computation_contracts" / "calculation-config"
STEPPED = FIXTURES / "valid" / "stepped-minimal.json"
FULL = FIXTURES / "valid" / "stepped-full.json"
UNIFIED = SAMPLES / "valid" / "1.0" / "unified-minimal.json"


@pytest.mark.parametrize(
    ("path", "is_unified"),
    [
        (SAMPLES / "valid" / "1.0" / "minimal.json", False),
        (STEPPED, False),
        (FULL, False),
        (UNIFIED, True),
    ],
    ids=["published-stepped", "explicit-null", "multi-plugin-stepped", "published-unified"],
)
def test_public_config_round_trip(path: Path, is_unified: bool) -> None:
    source = path.read_bytes()
    raw = json.loads(source)
    # The examples list every field required by formats/calculation-config.md.
    schema = load_calculation_config_schema()
    assert set(schema["required"]) == set(raw)
    Draft202012Validator(schema).validate(raw)

    config = parse_calculation_config_json(source)
    assert config.is_unified is is_unified
    assert config.to_dict() == raw
    assert CalculationConfig.from_frozen(raw).to_dict() == raw


def test_freezing_preserves_nested_stage_parameters() -> None:
    raw = json.loads(FULL.read_bytes())
    config = validate_calculation_config(raw)
    restored = CalculationConfig.from_frozen(raw)

    assert config.slot_options("generator")["acceleration"] == {"mode": "on_demand_mutex"}
    assert config.slot_options("solver") == {}
    assert restored.slot_options("generator") == config.slot_options("generator")
    assert validate_calculation_config(json.loads(STEPPED.read_bytes())).slot_options("solver") == {}

    for frozen in (config, restored):
        with pytest.raises(FrozenInstanceError):
            frozen.mode = "other"  # type: ignore[misc]
        with pytest.raises(TypeError):
            frozen.options["generator"]["extra"] = 1  # type: ignore[index]
        with pytest.raises(TypeError):
            frozen.evaluators[0]["parameters"]["extra"] = 1  # type: ignore[index]
        with pytest.raises(TypeError):
            frozen.predictions[0]["parameters"]["extra"] = 1  # type: ignore[index]


@pytest.mark.parametrize(
    ("directory", "filename", "diagnostic"),
    [
        (PUBLISHED_INVALID, "bad-precision.json", r"precision.*ultra"),
        (PUBLISHED_INVALID, "bad-slotted-options.json", r"options.*gap_rel"),
        (PUBLISHED_INVALID, "both-generator-and-algorithm.json", r"null"),
        (PUBLISHED_INVALID, "discretization-rejected.json", r"discretization"),
        (PUBLISHED_INVALID, "empty-outputs.json", r"outputs"),
        (PUBLISHED_INVALID, "legacy-convergence-rejected.json", r"convergence"),
        (PUBLISHED_INVALID, "missing-mode.json", r"mode"),
        (PUBLISHED_INVALID, "neither-generator-nor-algorithm.json", r"generator"),
        (FIXTURES / "invalid", "bool-seed-rejected.json", r"seed"),
        (FIXTURES / "invalid", "missing-explicit-null-algorithm.json", r"algorithm"),
        (FIXTURES / "invalid", "missing-explicit-null-seed.json", r"seed"),
        (FIXTURES / "invalid", "nonpositive-time-limit.json", r"time_limit_seconds"),
        (FIXTURES / "invalid", "partial-stepped-missing-solver.json", r"solver"),
        (FIXTURES / "invalid", "stepped-with-algorithm-options-slot.json", r"options"),
        (FIXTURES / "invalid", "unified-with-generator-options-slot.json", r"options"),
    ],
)
def test_schema_and_parser_reject_invalid_samples(
    directory: Path, filename: str, diagnostic: str
) -> None:
    source = (directory / filename).read_bytes()
    validator = Draft202012Validator(load_calculation_config_schema())
    assert not validator.is_valid(json.loads(source))
    with pytest.raises(ValueError, match=diagnostic):
        parse_calculation_config_json(source)


@pytest.mark.parametrize(
    ("directory", "filename", "diagnostic"),
    [
        (PUBLISHED_INVALID, "duplicate-target.json", r"prediction\.target.*不得重复"),
        (FIXTURES / "invalid", "duplicate-evaluator-ref.json", r"evaluators.*不得重复"),
    ],
)
def test_unique_prediction_targets_and_evaluator_refs(
    directory: Path, filename: str, diagnostic: str
) -> None:
    raw = json.loads((directory / filename).read_bytes())
    with pytest.raises(ValueError, match=diagnostic):
        validate_calculation_config(raw)


@pytest.mark.parametrize("precision", ["low", "high"])
def test_config_accepts_supported_precisions(precision: str) -> None:
    raw = {**json.loads(STEPPED.read_bytes()), "precision": precision}
    assert validate_calculation_config(raw).precision == precision


@pytest.mark.parametrize(
    ("changes", "diagnostic"),
    [
        ({"mode": ""}, r"mode"),
        ({"time_limit_seconds": 1.5}, r"time_limit_seconds"),
        ({"time_limit_seconds": True}, r"time_limit_seconds"),
        ({"predictions": None}, r"predictions"),
        ({"options": None}, r"options"),
        (
            {
                "predictions": [
                    {
                        "target": {"instance": "pv1", "interface": "power_out"},
                        "algorithm": "not-a-ref",
                        "parameters": {},
                    }
                ]
            },
            r"predictions/0/algorithm",
        ),
        ({"evaluators": [{"evaluator": "not-a-ref", "parameters": {}}]}, r"evaluators/0/evaluator"),
    ],
)
def test_config_field_shapes(changes: dict, diagnostic: str) -> None:
    raw = {**json.loads(STEPPED.read_bytes()), **changes}
    with pytest.raises(ValueError, match=diagnostic):
        validate_calculation_config(raw)


@pytest.mark.parametrize(("slot", "value"), [("generator", float("nan")), ("solver", float("inf"))])
def test_json_parser_rejects_nonfinite_constants(slot: str, value: float) -> None:
    raw = json.loads(STEPPED.read_bytes())
    raw["options"] = {slot: {"x": value}}
    with pytest.raises(ValueError, match="非有限常量"):
        parse_calculation_config_json(json.dumps(raw))


def test_mapping_validator_rejects_nonfinite_stage_parameters() -> None:
    raw = json.loads(FULL.read_bytes())
    raw["predictions"][0]["parameters"]["x"] = float("inf")
    with pytest.raises(ValueError, match=r"predictions.*非有限"):
        validate_calculation_config(raw)

    raw = json.loads(FULL.read_bytes())
    raw["evaluators"][0]["parameters"]["x"] = float("-inf")
    with pytest.raises(ValueError, match=r"evaluators.*非有限"):
        validate_calculation_config(raw)
