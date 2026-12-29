"""Solver Bundle manifest and its public file handoff."""

from __future__ import annotations

import json
from dataclasses import FrozenInstanceError, replace
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from iesplan.computation import (
    CalculationConfig,
    SolverBundle,
    SolverBundleManifest,
    StagePluginSpec,
    export_bundle_files,
    load_bundle_schema,
    manifest_to_yaml_bytes,
    normalize_bundle,
    validate_bundle,
)
from iesplan.core.content import MemoryContent, read_content
from iesplan.core.yamlmini import load as yaml_load

SAMPLES = Path(__file__).parent.parent / "iesplan" / "computation" / "samples" / "solver-bundle"
PUBLISHED = SAMPLES / "valid" / "1.0" / "minimal.json"
PUBLISHED_INVALID = SAMPLES / "invalid" / "1.0"
FIXTURES = Path(__file__).parent / "fixtures" / "computation_contracts" / "solver-bundle"
OFFICIAL = FIXTURES / "valid" / "mps-minimal.json"


@pytest.mark.parametrize("path", [PUBLISHED, OFFICIAL], ids=["published", "official-mps"])
def test_public_manifest_round_trip(path: Path) -> None:
    raw = json.loads(path.read_bytes())
    schema = load_bundle_schema()
    assert set(schema["required"]) == set(raw)
    assert set(schema["properties"]["bundle"]["required"]) == set(raw["bundle"])
    Draft202012Validator(schema).validate(raw)

    manifest = validate_bundle(raw)
    assert manifest.to_dict() == raw
    with pytest.raises(FrozenInstanceError):
        manifest.bundle = {}  # type: ignore[misc]

    yaml_bytes = manifest_to_yaml_bytes(manifest)
    assert yaml_bytes.endswith(b"\n")
    assert manifest_to_yaml_bytes(manifest) == yaml_bytes
    restored = validate_bundle(yaml_load(yaml_bytes.decode("utf-8")))
    assert restored.to_dict() == raw


def test_export_contains_manifest_and_declared_input_contents() -> None:
    manifest = validate_bundle(json.loads(OFFICIAL.read_bytes()))
    inputs = {
        "input/problem.mps": b"NAME DEMO\nENDATA\n",
        "input/parameters.json": b'{"column_count": 1}\n',
        "input/parameters.jsonl": b'["column_names", ["x0"]]\n',
    }
    bundle = SolverBundle(
        manifest=manifest,
        files={path: MemoryContent(data) for path, data in inputs.items()},
    )

    exported = export_bundle_files(bundle)
    assert {path: read_content(body) for path, body in exported.items()} == {
        "bundle.yaml": manifest_to_yaml_bytes(manifest),
        **inputs,
    }
    with pytest.raises(ValueError, match="必须恰好对应"):
        SolverBundle(manifest=manifest, files={"input/problem.mps": bundle.files["input/problem.mps"]})


@pytest.mark.parametrize(
    ("directory", "filename", "diagnostic"),
    [
        (PUBLISHED_INVALID, "absolute-output-path.json", r"outputs/0"),
        (PUBLISHED_INVALID, "bad-schema-word.json", r"schema"),
        (PUBLISHED_INVALID, "escaping-input-path.json", r"inputs/0"),
        (PUBLISHED_INVALID, "extra-top-level-key.json", r"calculation"),
        (PUBLISHED_INVALID, "legacy-command-rejected.json", r"command"),
        (PUBLISHED_INVALID, "legacy-result-adapter-rejected.json", r"result_adapter"),
        (FIXTURES / "invalid", "absolute-input-path.json", r"inputs/0"),
        (FIXTURES / "invalid", "escaping-output-path.json", r"outputs/0"),
        (FIXTURES / "invalid", "input-outside-input-dir.json", r"inputs/0"),
        (FIXTURES / "invalid", "legacy-bundle-solver-rejected.json", r"bundle.*solver"),
        (FIXTURES / "invalid", "missing-contract-field.json", r"bundle.*contract"),
        (FIXTURES / "invalid", "output-outside-output-dir.json", r"outputs/0"),
        (FIXTURES / "invalid", "reserved-manifest-input-path.json", r"inputs/0"),
    ],
)
def test_schema_and_reader_reject_invalid_manifests(
    directory: Path, filename: str, diagnostic: str
) -> None:
    raw = json.loads((directory / filename).read_bytes())
    assert not Draft202012Validator(load_bundle_schema()).is_valid(raw)
    with pytest.raises(ValueError, match=diagnostic):
        validate_bundle(raw)


@pytest.mark.parametrize(
    ("filename", "diagnostic"),
    [
        ("reserved-manifest-input-path.json", r"保留清单路径"),
        ("input-outside-input-dir.json", r"'input/'"),
        ("output-outside-output-dir.json", r"'output/'"),
    ],
)
def test_manifest_constructor_enforces_file_locations(filename: str, diagnostic: str) -> None:
    # A generator can construct a manifest directly, without reading JSON.
    raw = json.loads((FIXTURES / "invalid" / filename).read_bytes())
    with pytest.raises(ValueError, match=diagnostic):
        SolverBundleManifest(**raw)


@pytest.mark.parametrize(("field", "directory"), [("inputs", "input"), ("outputs", "output")])
@pytest.mark.parametrize("traversal", ["../escape", "..", "sub/../escape"])
def test_schema_and_reader_reject_traversal_within_declared_directory(
    field: str, directory: str, traversal: str
) -> None:
    raw = json.loads(PUBLISHED.read_bytes())
    raw[field][0]["path"] = f"{directory}/{traversal}"
    assert not Draft202012Validator(load_bundle_schema()).is_valid(raw)
    with pytest.raises(ValueError, match=rf"{field}/0/path"):
        validate_bundle(raw)


@pytest.mark.parametrize(
    ("path", "diagnostic"),
    [
        (FIXTURES / "invalid" / "duplicate-input-path.json", r"inputs.*不得重复"),
        (PUBLISHED_INVALID / "missing-primal-output.json", r"output/primal_solution\.json"),
    ],
)
def test_manifest_business_constraints(path: Path, diagnostic: str) -> None:
    raw = json.loads(path.read_bytes())
    with pytest.raises(ValueError, match=diagnostic):
        validate_bundle(raw)


@pytest.mark.parametrize(
    ("field", "value"),
    [("required", False), ("media_type", "text/plain")],
)
def test_primal_solution_is_a_required_json_output(field: str, value: bool | str) -> None:
    raw = json.loads(PUBLISHED.read_bytes())
    raw["outputs"][0][field] = value
    with pytest.raises(ValueError, match=r"primal_solution\.json.*required=true.*application/json"):
        validate_bundle(raw)


def test_additional_outputs_can_be_declared_once_and_keep_their_order() -> None:
    raw = json.loads(PUBLISHED.read_bytes())
    raw["outputs"].insert(
        0, {"path": "output/diagnostics.json", "media_type": "application/json", "required": False}
    )
    assert validate_bundle(raw).to_dict()["outputs"] == raw["outputs"]

    raw["outputs"].append({**raw["outputs"][0], "media_type": "text/plain"})
    with pytest.raises(ValueError, match=r"outputs.*不得重复"):
        validate_bundle(raw)


def test_bundle_requires_json_mapping_and_typed_manifest() -> None:
    with pytest.raises(TypeError):
        normalize_bundle({"inputs": [{"path": "a", "content": b"bytes"}]})
    with pytest.raises(TypeError):
        validate_bundle([("schema", "ies.solver-bundle")])  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        manifest_to_yaml_bytes({"schema": "ies.solver-bundle"})  # type: ignore[arg-type]


def test_bundle_binding_against_stage_specs_and_config() -> None:
    raw = json.loads(OFFICIAL.read_bytes())
    empty_parameters = {"type": "object", "additionalProperties": False}
    generator = StagePluginSpec(
        plugin_id="ies.generator.highs_milp",
        version="1.1.0",
        kind="generator",
        produces=("ies.solver-bundle.mps@1.0.0",),
        parameters_schema=empty_parameters,
    )
    solver = StagePluginSpec(
        plugin_id="ies.solver.highs",
        version="1.16.1",
        kind="solver",
        consumes=("ies.solver-bundle.mps@1.0.0",),
        parameters_schema=empty_parameters,
    )
    config = CalculationConfig(
        mode="planning",
        generator=generator.ref,
        solver=solver.ref,
        precision="medium",
        time_limit_seconds=600,
        outputs=("solution",),
    )
    assert validate_bundle(raw, generator_spec=generator, solver_spec=solver, config=config).to_dict() == raw

    cases = [
        ({"generator_spec": replace(generator, plugin_id="other.generator")}, r"生成器与插件描述不一致"),
        ({"config": replace(config, generator="other.generator@1.0.0")}, r"生成器与计算配置不一致"),
        ({"generator_spec": replace(generator, produces=("acme.other-bundle@1.0.0",))}, r"produces"),
        (
            {"solver_spec": replace(solver, consumes=("acme.other-bundle@1.0.0",))},
            r"consumes.*不兼容 Bundle 契约",
        ),
        (
            {"config": replace(config, generator=None, solver=None, algorithm="acme.search@1.0.0")},
            r"一体化配置",
        ),
    ]
    for changes, diagnostic in cases:
        binding = {"generator_spec": generator, "solver_spec": solver, "config": config, **changes}
        with pytest.raises(ValueError, match=diagnostic):
            validate_bundle(raw, **binding)


def test_bundle_math_model_serialization_schema_and_validation() -> None:
    """Slice 1: bundle.yaml math_model optional serialization, paired hints, and generator closure."""
    from iesplan.core.schemas import load_contract_schema

    raw = json.loads(OFFICIAL.read_bytes())
    # Without math_model: to_dict() MUST NOT include "math_model" key (legacy byte parity).
    legacy_manifest = validate_bundle(raw)
    assert "math_model" not in legacy_manifest.to_dict()

    math_model = {
        "problem_type": "milp",
        "required_capabilities": [
            "linear_objective",
            "linear_constraints",
            "integer_vars",
            "binary_vars",
        ],
        "structure_hints_path": "input/model_structure.json",
        "structure_hints_schema": "ies.model-structure@1.0.0",
        "stats": {
            "num_columns": 120,
            "num_rows": 80,
            "num_nonzeros": 400,
            "num_integer_vars": 10,
            "num_binary_vars": 10,
            "num_sos1": 0,
        },
    }
    raw_with_mm = {
        **raw,
        "inputs": [
            *raw["inputs"],
            {"path": "input/model_structure.json", "media_type": "application/json"},
        ],
        "math_model": math_model,
    }
    manifest_mm = validate_bundle(raw_with_mm)
    dumped = manifest_mm.to_dict()
    assert dumped["math_model"] == math_model
    yaml_bytes = manifest_to_yaml_bytes(manifest_mm)
    assert validate_bundle(yaml_load(yaml_bytes.decode("utf-8"))).to_dict()["math_model"] == math_model

    # dependentRequired: structure_hints_path and structure_hints_schema must appear in pairs.
    bundle_validator = Draft202012Validator(load_bundle_schema())
    sos = {"problem_type": "milp", "required_capabilities": ["sos1"], "stats": {"num_sos1": 1}}
    validate_bundle({**raw, "math_model": sos})
    for invalid in (
        {**sos, "problem_type": "lp"},
        {**sos, "required_capabilities": []},
        {**math_model, "problem_type": "lp", "stats": {"num_integer_vars": 1}},
        {**math_model, "problem_type": "lp", "stats": {"num_binary_vars": 1}},
        {**math_model, "structure_hints_schema": "ies.model-structure@2.0.0"},
    ):
        assert not bundle_validator.is_valid({**raw_with_mm, "math_model": invalid}), invalid
    only_path = {
        **raw_with_mm,
        "math_model": {k: v for k, v in math_model.items() if k != "structure_hints_schema"},
    }
    assert not bundle_validator.is_valid(only_path)
    with pytest.raises(ValueError, match="structure_hints_schema"):
        validate_bundle(only_path)

    only_schema = {
        **raw_with_mm,
        "math_model": {k: v for k, v in math_model.items() if k != "structure_hints_path"},
    }
    assert not bundle_validator.is_valid(only_schema)
    with pytest.raises(ValueError, match="structure_hints_path"):
        validate_bundle(only_schema)

    # structure_hints_path not listed in manifest.inputs must be rejected by validate_bundle().
    undeclared_hints = {**raw, "math_model": math_model}
    with pytest.raises(ValueError, match=r"structure_hints_path.*manifest\.inputs"):
        validate_bundle(undeclared_hints)

    # Generator declaring math_model MUST emit bundle.math_model; legacy generator stays exempt.
    empty_parameters = {"type": "object", "additionalProperties": False}
    gen_with_mm = StagePluginSpec(
        plugin_id="ies.generator.highs_milp",
        version="1.1.0",
        kind="generator",
        produces=("ies.solver-bundle.mps@1.0.0",),
        parameters_schema=empty_parameters,
        math_model={
            "problem_type": "milp",
            "required_capabilities": ["linear_objective", "linear_constraints", "integer_vars"],
        },
    )
    gen_legacy = replace(gen_with_mm, math_model=None)
    assert validate_bundle(raw, generator_spec=gen_legacy).math_model is None
    with pytest.raises(ValueError, match=r"已声明 math_model.*必须提供实例 math_model"):
        validate_bundle(raw, generator_spec=gen_with_mm)
    assert validate_bundle(raw_with_mm, generator_spec=gen_with_mm).math_model is not None

    # model-structure-1.0.0.schema.json positive & negative cases.
    ms_validator = Draft202012Validator(load_contract_schema("model-structure-1.0.0.schema.json"))
    valid_ms = {
        "schema": "ies.model-structure",
        "schema_version": "1.0.0",
        "problem_type": "milp",
        "num_columns": 120,
        "num_rows": 80,
        "complementarity_families": [
            {"family_id": "bat:mutex", "kind": "technical", "pairs": [[10, 1, 2, 20, 21]]}
        ],
        "integer_groups": {"strategic": [0], "step": [11, 12]},
        "global_continuous_cols": [3, 4],
        "column_scale_exponents": {"0": 2, "10": -3},
        "extensions": {},
    }
    ms_validator.validate(valid_ms)
    # Minimal document + empty integer_groups certifying zero non-mutex integers.
    ms_validator.validate(
        {
            "schema": "ies.model-structure",
            "schema_version": "1.0.0",
            "problem_type": "lp",
            "num_columns": 10,
            "num_rows": 5,
            "integer_groups": {"strategic": [], "step": []},
        }
    )

    invalid_ms_cases = [
        {k: v for k, v in valid_ms.items() if k != "problem_type"},
        {**valid_ms, "problem_type": "unknown"},
        {
            **valid_ms,
            "complementarity_families": [{"family_id": "f", "kind": "technical", "pairs": [[1, 2, 3, 4]]}],
        },
        {**valid_ms, "integer_groups": {"strategic": [1, 1], "step": []}},
        {**valid_ms, "integer_groups": {}},
        {**valid_ms, "integer_groups": {"step": []}},
        {**valid_ms, "column_scale_exponents": {"1": 0}},
        {**valid_ms, "column_scale_exponents": {"01": 2}},
        {**valid_ms, "column_scale_exponents": {"1": 1.5}},
        {**valid_ms, "unexpected_key": True},
    ]
    for bad_ms in invalid_ms_cases:
        assert not ms_validator.is_valid(bad_ms), bad_ms
