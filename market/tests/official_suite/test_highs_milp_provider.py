"""首个真实 GeneratorProvider 测试：highs_milp@4.0.0。

只覆盖公开行为，不测私有实现，不启动 solver；正常生成一律走
``registry.resolve(config).generate(...)`` 正式路径：

- 真实 campus 直接输入生成完整 SolverBundle 聚合：manifest、problem.mps
  bytes、元数据 bytes、结构化 command、原始输出声明、unit map/objective
  offset/objective unit、逐字节确定性、不写工作目录；
- provider 特有检查：未知 outputs 与未知价格类型即明确拒绝，无
  fallback；实际绑定的 constant/time_series 计费均接受（时变价格由
  第三项价格区逐点计价）（通用 generator/mode/精度/solver/options
  门禁只在 registry 侧覆盖，不在此重复证明）；
- 注册表注册真实 provider 实例：resolve/get 返回可调用 provider，
  快照与 to_dict 只公开 descriptor 数据；重复/协议不符/引用不一致/
  不可用即整体构建失败。

HiGHS CLI 真实执行验证不在本文件（见 Docker 集成探针记录），本文件
任何测试均不得启动外部进程。
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import highspy
import pytest
from _compiler_testkit import HIGHS_MILP_PROVIDER, build_project_model
from bundle_testkit import content_bytes, materialized_file
from device_testkit import validate_assembly_text
from economics_cases import tiered_tariff
from iesplan.assembly import ValidatedAssemblyArtifact, ValidationReceipt
from iesplan.computation import (
    CalculationConfig,
    GeneratorProvider,
    MaterializedPriceSeries,
    MaterializedSet,
    SolverBundle,
    SolverBundleManifest,
    build_registry,
    export_bundle_files,
    materialize_non_predictive_series,
)
from iesplan.computation.errors import ComputationUnavailableError as PlatformUnavailableError
from iesplan.core.yamlmini import load as load_yaml
from iesplan.finance import effective_from_yaml
from iesplan.modeling import build_math_contribution
from milp.highs_milp import GENERATOR_REF, SOLVER_REF
from milp.mps import write_mps
from milp.normalized_input import ComputationUnavailableError

SAMPLES = Path(__file__).resolve().parents[3] / "backend" / "iesplan" / "assembly" / "samples"


def _evaluation():
    """campus 合成评价确认（与物化同一 N=1/K=0 口径，冻结值直传）。"""
    from iesplan.finance import EvaluationInput

    return EvaluationInput(
        evaluation_years=1,
        construction_period=0,
        operation_years=1,
        discount_rate=0.08,
        construction_payments=(),
    )


def _campus_inputs(*, outputs=("solution", "metrics"), seed=None):
    """真实 campus 直接输入（validator 签发 + 目录贡献 + 物化序列 + 评价确认）。"""
    text = (SAMPLES / "valid" / "campus.assembly.yaml").read_text(encoding="utf-8")
    validated = validate_assembly_text(text, package_dir=SAMPLES)
    assert validated.ok, [
        (d.code, d.params) for d in validated.diagnostics if d.blocking
    ]
    artifact = validated.artifact
    from iesplan.devices import document_from_assembly_node

    doc = json.loads(artifact.canonical_text)
    models = {}
    for inst, dev in doc["devices"].items():
        built = build_math_contribution(document_from_assembly_node(inst, dev))
        assert built.ok, (inst, built.diagnostics)
        models[inst] = built.contribution
    finance = effective_from_yaml(
        (SAMPLES / "finance" / "campus.effective-finance.yaml").read_text(
            encoding="utf-8"
        )
    )

    def collect(node, found: set):
        if isinstance(node, dict):
            content = node.get("content")
            if isinstance(content, dict) and "object_id" in content:
                found.add(content["object_id"])
            for value in node.values():
                collect(value, found)
        elif isinstance(node, list):
            for value in node:
                collect(value, found)

    object_ids: set = set()
    collect(doc["devices"], object_ids)
    resources = {}
    for object_id in sorted(object_ids):
        rel = object_id[5:] if object_id.startswith("file:") else object_id
        resources[object_id] = (SAMPLES / rel).read_bytes()
    mat = materialize_non_predictive_series(artifact, resources, operation_years=1)
    return artifact, models, mat, finance, _planning_config(outputs=outputs, seed=seed), _evaluation()


def _planning_config(*, outputs=("solution", "metrics"), seed=None):
    return CalculationConfig(
        mode="planning",
        generator=GENERATOR_REF,
        solver=SOLVER_REF,
        precision="medium",
        time_limit_seconds=600,
        outputs=list(outputs),
        seed=seed,
    )


def _resolved_generate(*args, **kwargs):
    """正式路径：registry 精确选择 + 通用门禁后调用 generate。"""
    artifact, models, materialized, finance, config, evaluation = _campus_inputs(*args, **kwargs)
    provider = build_registry((HIGHS_MILP_PROVIDER,)).resolve(config)
    assert provider is HIGHS_MILP_PROVIDER
    return (
        provider.generate(artifact, models, materialized, finance, config, evaluation),
        (artifact, models, materialized, finance, config, evaluation),
    )


@pytest.mark.parametrize("reason", ["cancelled", "fenced"])
def test_generator_cooperatively_stops_during_model_build(reason: str) -> None:
    """真实生成器在模型展开中消费停止探针，不等整个 Bundle 完工。"""
    inputs = _campus_inputs()
    calls = 0

    def stop() -> str | None:
        nonlocal calls
        calls += 1
        return reason if calls >= 3 else None

    provider = build_registry((HIGHS_MILP_PROVIDER,)).resolve(inputs[4])
    with pytest.raises(ComputationUnavailableError) as exc:
        provider.generate_with_stop(*inputs, stop=stop)
    assert exc.value.reason == reason
    assert calls >= 3


@pytest.mark.parametrize(
    ("unit", "threshold", "first", "second"),
    [("kWh", "500", "1.0", "0.4"), ("GWh", "0.0005", "1000000", "400000")],
    ids=["kWh", "GWh"],
)
def test_decreasing_tiered_mps_scale(
    tmp_path: Path, unit: str, threshold: str, first: str, second: str,
) -> None:
    """Inspect the exported model for the same 500 kWh tariff without running the solver."""
    inputs = tiered_tariff(first, second, threshold=threshold, unit=unit)
    config = _planning_config(seed=0)
    provider = build_registry((HIGHS_MILP_PROVIDER,)).resolve(config)
    bundle = provider.generate(**inputs, config=config)
    path = tmp_path / "problem.mps"
    path.write_bytes(materialized_file(bundle, "input/problem.mps"))
    reader = highspy.Highs()
    assert reader.readModel(str(path)) == highspy.HighsStatus.kOk
    lp = reader.getLp()
    coefficients = [abs(v) for v in lp.a_matrix_.value_ if v]
    largest_bound = max(abs(v) for v in lp.col_upper_ if math.isfinite(v))
    largest_value = max(largest_bound, max(coefficients))
    smallest_coefficient = min(coefficients)
    # In joules, one ULP of the old Big-M and tier bounds exceeded the feasibility tolerance.
    _, tolerance = reader.getOptionValue("primal_feasibility_tolerance")
    assert math.ulp(largest_value) <= tolerance
    # Large billing units must also preserve the small coefficients in the energy balance.
    assert smallest_coefficient >= 1e-6


def test_campus_generate_full_bundle() -> None:
    """campus 生成完整聚合：契约解耦 manifest/文件/输出声明互相一致。"""
    bundle, _ = _resolved_generate()
    assert isinstance(bundle, SolverBundle)
    manifest = bundle.manifest
    assert isinstance(manifest, SolverBundleManifest)
    assert manifest.bundle["generator"] == GENERATOR_REF
    assert manifest.bundle["contract"] == "ies.solver-bundle.mps@1.0.0"
    assert [e["path"] for e in manifest.inputs] == [
        "input/problem.mps",
        "input/parameters.json",
        "input/parameters.jsonl",
        "input/acceleration.json",
    ]
    assert [e["media_type"] for e in manifest.inputs] == [
        "application/mps",
        "application/json",
        "application/x-ndjson",
        "application/json",
    ]
    assert set(bundle.files) == {
        "input/problem.mps",
        "input/parameters.json",
        "input/parameters.jsonl",
        "input/acceleration.json",
    }
    assert manifest.outputs == (
        {
            "path": "output/primal_solution.json",
            "media_type": "application/json",
            "required": True,
        },
    )
    assert manifest.extensions == {}
    metadata = json.loads(materialized_file(bundle, "input/parameters.json").decode("utf-8"))
    assert metadata["generator"] == GENERATOR_REF
    assert metadata["precision"] == "medium"
    assert metadata["seed"] == 0
    assert metadata["outputs"] == ["solution", "metrics"]
    assert metadata["assembly"]["id"] == "campus_demo"
    assert isinstance(metadata["objective_offset"], float)
    assert metadata["objective_unit"] == "CNY"
    artifact, models, materialized, finance, config, evaluation = _campus_inputs()
    from _compiler_testkit import _model_request  # noqa: E402
    from milp.presolve import presolve_fixed_columns  # noqa: E402
    from milp.project import build_project_model_package_from_normalized  # noqa: E402

    proven_fixed: dict[str, float] = {}
    req = _model_request(artifact, models, materialized, finance, (), config=config, evaluation=evaluation)
    model, unit_map, objective_unit, _, _, _, _ = build_project_model_package_from_normalized(
        req, proven_fixed=proven_fixed
    )
    presolved = presolve_fixed_columns(model, proven_fixed=proven_fixed)
    mps_text, offset = write_mps(presolved.model)
    assert materialized_file(bundle, "input/problem.mps") == mps_text.encode("utf-8")
    assert metadata["objective_offset"] == pytest.approx(offset)
    assert metadata["objective_unit"] == objective_unit == "CNY"


def test_generate_is_byte_deterministic_and_writes_nothing(
    tmp_path, monkeypatch
) -> None:
    """同一输入逐字节相同；生成过程不写工作目录。"""
    first, _ = _resolved_generate(seed=7)
    second, _ = _resolved_generate(seed=7)
    assert content_bytes(export_bundle_files(first)) == content_bytes(export_bundle_files(second))
    meta = json.loads(materialized_file(first, "input/parameters.json").decode("utf-8"))
    assert meta["seed"] == 7
    monkeypatch.chdir(tmp_path)
    _resolved_generate()
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("limit", [1, 15, 600, 43200])
def test_bundle_generation_ignores_runtime_budget_and_freezes_deterministically(limit: int) -> None:
    """契约解耦 Bundle 不包含求解器运行时命令行与超时期限，且冻结输出逐字节确定。"""
    artifact, models, materialized, finance, base_config, evaluation = _campus_inputs(seed=42)
    config = CalculationConfig(
        mode=base_config.mode,
        generator=base_config.generator,
        solver=base_config.solver,
        precision=base_config.precision,
        time_limit_seconds=limit,
        outputs=list(base_config.outputs),
        seed=base_config.seed,
    )
    provider = build_registry((HIGHS_MILP_PROVIDER,)).resolve(config)
    first = provider.generate(artifact, models, materialized, finance, config, evaluation)
    second = provider.generate(artifact, models, materialized, finance, config, evaluation)

    exported_first = export_bundle_files(first)
    exported_second = export_bundle_files(second)
    assert content_bytes(exported_first) == content_bytes(exported_second)

    frozen_bytes = content_bytes({"bundle.yaml": exported_first["bundle.yaml"]})["bundle.yaml"]
    frozen_manifest = load_yaml(frozen_bytes.decode("utf-8"))
    assert frozen_manifest["bundle"] == {
        "generator": GENERATOR_REF,
        "contract": "ies.solver-bundle.mps@1.0.0",
    }
    meta = json.loads(materialized_file(first, "input/parameters.json").decode("utf-8"))
    assert meta["seed"] == 42


def _config_with(**kwargs) -> CalculationConfig:
    kwargs.setdefault("mode", "planning")
    kwargs.setdefault("generator", GENERATOR_REF)
    kwargs.setdefault("solver", SOLVER_REF)
    kwargs.setdefault("precision", "medium")
    kwargs.setdefault("time_limit_seconds", 600)
    kwargs.setdefault("outputs", ["solution"])
    return CalculationConfig(**kwargs)


def test_generate_rejects_unknown_outputs() -> None:
    """未知输出请求在 descriptor 通用门禁拒绝，不进入 Bundle 生成。"""
    artifact, models, materialized, finance, config, evaluation = _campus_inputs(
        outputs=["solution", "trace"]
    )
    with pytest.raises(PlatformUnavailableError, match="不支持所选 outputs"):
        build_registry((HIGHS_MILP_PROVIDER,)).resolve(config)


def test_generate_accepts_bound_time_series_with_prices() -> None:
    """实际绑定的时变价格随第三项价格区接受；未绑定的快照条目不触发。"""
    artifact, models, materialized, finance, config, evaluation = _campus_inputs()
    doc = json.loads(artifact.canonical_text)
    doc["devices"]["grid"]["economics"]["energy_tariffs"]["electricity_import"]["pricing"] = {
        "kind": "time_series",
        "mode": "data_full",
        "path": "datasets/v1.csv",
        "column": "price",
        "content": {"object_id": "test-oid", "media_type": "text/csv"},
        "series_meta": {"resolution": "1h", "point_count": 8760, "unit": "CNY/kWh"},
    }
    rebound = ValidatedAssemblyArtifact(
        canonical_text=json.dumps(doc), receipt=ValidationReceipt(),
    )
    priced = MaterializedSet(
        operation_years=materialized.operation_years,
        series=materialized.series,
        prices=(
            MaterializedPriceSeries(
                price_id="grid__electricity_import",
                point_count=8760,
                resolution="1h",
                unit="CNY/kWh",
                values=(0.5,) * 8760,
                source={"kind": "price_series", "object_id": "test-oid"},
            ),
        ),
    )
    provider = build_registry((HIGHS_MILP_PROVIDER,)).resolve(config)
    bundle = provider.generate(rebound, models, priced, finance, config, _evaluation())
    assert isinstance(bundle, SolverBundle)


def test_generate_rejects_unknown_price_kind() -> None:
    """未知价格类型仍明确拒绝（门禁残留分支；经冻结制品旁路构造触达门禁）。"""
    artifact, models, materialized, finance, config, evaluation = _campus_inputs()
    doc = json.loads(artifact.canonical_text)
    doc["devices"]["grid"]["economics"]["energy_tariffs"]["electricity_import"]["pricing"] = {
        "kind": "weird_kind",
    }
    tampered = ValidatedAssemblyArtifact(
        canonical_text=json.dumps(doc), receipt=ValidationReceipt(),
    )
    provider = build_registry((HIGHS_MILP_PROVIDER,)).resolve(config)
    with pytest.raises(ComputationUnavailableError) as exc_info:
        provider.generate(tampered, models, materialized, finance, config, evaluation)
    assert exc_info.value.reason == "unsupported-tariff"


def test_registry_registers_real_provider() -> None:
    """注册表返回真实可调用 provider；快照/to_dict 只公开描述符数据。"""
    registry = build_registry((HIGHS_MILP_PROVIDER,))
    assert len(registry) == 1
    provider = registry.resolve(_config_with())
    assert isinstance(provider, GeneratorProvider)
    assert provider is HIGHS_MILP_PROVIDER
    assert provider.ref == GENERATOR_REF
    assert provider.descriptor.ref == GENERATOR_REF
    assert callable(provider.generate)
    assert registry.get(GENERATOR_REF) is HIGHS_MILP_PROVIDER
    snapshot = registry.snapshot()
    assert [d.ref for d in snapshot] == [GENERATOR_REF]
    dumped = registry.to_dict()
    assert [g["generator_id"] for g in dumped["generators"]] == [
        "ies.generator.highs_milp"
    ]
    assert "generate" not in json.dumps(dumped)


class _FakeProvider:
    """注册表原子性测试替身（可配引用/描述符/可用性）。"""

    def __init__(self, ref, descriptor, available=True):
        self._ref = ref
        self._descriptor = descriptor
        self._available = available

    @property
    def ref(self):
        return self._ref

    @property
    def descriptor(self):
        return self._descriptor

    def available(self):
        return self._available

    def generate(self, artifact, models, materialized, finance, config, evaluation):
        raise AssertionError("测试替身不应被调用")


def _fake_descriptor(ref: str):
    from iesplan.computation import GeneratorDescriptor

    stable, _, version = ref.partition("@")
    return GeneratorDescriptor(
        generator_id=stable,
        version=version,
        options_schema={
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
        assembly_schema_version="1.0.0",
        modes=("planning",),
        outputs=("solution",),
        precisions=("medium",),
        solvers=(SOLVER_REF,),
        resource_limits={},
        unit_system="SI",
        seed_semantics="test",
    )


def test_registry_build_fails_atomically() -> None:
    """重复/协议不符/引用不一致/不可用即整体构建失败，不发布半表。"""
    good = _FakeProvider("t.provider@1.0.0", _fake_descriptor("t.provider@1.0.0"))
    with pytest.raises(ValueError, match="重复注册"):
        build_registry((good, good))
    with pytest.raises(TypeError):
        build_registry((good, object()))
    mismatch = _FakeProvider(
        "t.provider@1.0.0", _fake_descriptor("t.other@1.0.0")
    )
    with pytest.raises(ValueError, match="不一致"):
        build_registry((mismatch,))
    down = _FakeProvider(
        "t.provider@1.0.0", _fake_descriptor("t.provider@1.0.0"),
        available=False,
    )
    with pytest.raises(PlatformUnavailableError):
        build_registry((down,))
    nodescriptor = _FakeProvider("t.provider@1.0.0", None)
    with pytest.raises(TypeError):
        build_registry((nodescriptor,))


def test_bundle_aggregate_requires_exact_manifest_files_match() -> None:
    """聚合检查：清单与文件映射恰好对应；输出只是声明。"""
    bundle, _ = _resolved_generate()
    manifest = bundle.manifest
    with pytest.raises(ValueError, match="恰好对应"):
        SolverBundle(
            manifest=manifest,
            files={"input/problem.mps": b"mps"},
        )
    with pytest.raises(TypeError):
        SolverBundle(
            manifest=manifest,
            files={
                "input/problem.mps": "not-bytes",
                "input/parameters.json": b"{}",
            },
        )
    exported = export_bundle_files(bundle)
    assert set(exported) == {
        "bundle.yaml",
        "input/problem.mps",
        "input/parameters.json",
        "input/parameters.jsonl",
        "input/acceleration.json",
    }
    assert exported["bundle.yaml"].endswith(b"\n")
    assert "output/" not in exported


def test_step_series_declared_from_variable_path() -> None:
    """步序列声明与建变量同一路径形成，不依赖命名模式。

    campus 真实直接输入：声明条目键齐全、series_id 唯一、每列真实存在于
    同次构造的模型变量且单位与 unit_map 同源、各条等长且非空；
    generate 写入 parameters.json 的声明与直接声明一致；
    manifest/元数据引用同步到 3.0.0。
    """
    from _compiler_testkit import step_series_declarations  # noqa: E402

    bundle, inputs = _resolved_generate()
    artifact, models, materialized, finance, config, evaluation = inputs
    model, unit_map, _objective_unit = build_project_model(
        artifact, models, materialized, finance, config, evaluation
    )
    model_names = {v.name for v in model.variables}
    decls = step_series_declarations(artifact, models, materialized, finance, evaluation)
    assert decls, "campus 应有可发布步变量"
    assert [sorted(d) for d in decls] == [
        ["columns", "instance_id", "series_id", "unit", "variable_id"] for _ in decls
    ]
    ids = [d["series_id"] for d in decls]
    assert len(set(ids)) == len(ids)
    assert ids == sorted(ids)
    lengths = set()
    for d in decls:
        assert d["series_id"] == f"{d['instance_id']}.{d['variable_id']}"
        assert d["columns"], d["series_id"]
        lengths.add(len(d["columns"]))
        for column in d["columns"]:
            assert column in model_names, column
            assert unit_map[column] == d["unit"], column
    assert len(lengths) == 1
    metadata = json.loads(materialized_file(bundle, "input/parameters.json").decode("utf-8"))
    assert len(metadata["step_series"]) == len(decls)
    for entry, decl in zip(metadata["step_series"], decls, strict=True):
        assert {k: entry[k] for k in ("instance_id", "series_id", "unit", "variable_id")} == {
            k: decl[k] for k in ("instance_id", "series_id", "unit", "variable_id")
        }
        assert (
            len(entry["columns"]) + entry.get("fixed_count", 0) + entry.get("affine_count", 0)
            == len(decl["columns"])
        )
        assert all(col in model_names for col in entry["columns"])
        assert isinstance(entry["scale"], float) and isinstance(entry["offset"], float)
    assert metadata["generator"] == GENERATOR_REF == "ies.generator.highs_milp@1.4.1"
    assert bundle.manifest.bundle["generator"] == GENERATOR_REF
    assert bundle.manifest.bundle["contract"] == "ies.solver-bundle.mps@1.0.0"
