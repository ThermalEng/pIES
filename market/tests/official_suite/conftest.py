"""Pytest harness for the official pIES computation suite (`market/artifacts/ies/*`).

Assembles all 4 official stage plugins via `pies_market.official_suite.assemble_official_plugin`
so every regression test in `market/tests/official_suite/` executes the actual packaged
plugin sources (including `_ies_shared/` injection), never retired `backend/iesplan/` code.
"""

from __future__ import annotations

import atexit
import importlib
import os
import shutil
import sys
import tempfile
import types
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

os.environ["IESPLAN_DB_URL"] = "sqlite+pysqlite://"
os.environ["IESPLAN_QUEUE"] = "memory"
os.environ.pop("IESPLAN_OFFICIAL_SUITE_DIR", None)


@pytest.fixture(autouse=True)
def _init_device_registry():
    from iesplan.devices import init_registry

    init_registry()
    yield

_THIS_DIR = Path(__file__).resolve().parent
MARKET_ROOT = _THIS_DIR.parents[1]
REPO_ROOT = MARKET_ROOT.parent
SDK_ROOT = REPO_ROOT / "sdk"
BACKEND_ROOT = REPO_ROOT / "backend"
BACKEND_TESTS_ROOT = BACKEND_ROOT / "tests"

for _p in (str(SDK_ROOT), str(MARKET_ROOT), str(BACKEND_ROOT), str(BACKEND_TESTS_ROOT), str(_THIS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from pies_market.official_suite import assemble_official_plugin  # noqa: E402

_ASSEMBLE_TMP = Path(tempfile.mkdtemp(prefix="pies-official-suite-tests-"))
atexit.register(lambda: shutil.rmtree(_ASSEMBLE_TMP, ignore_errors=True))

OFFICIAL_PLUGIN_DIRS: dict[str, Path] = {}
for _name, _rel in (
    ("predictor_naive", "artifacts/ies/ies.predictor.naive/1.0.0"),
    ("generator_highs_milp", "artifacts/ies/ies.generator.highs_milp/1.0.0"),
    ("solver_highs", "artifacts/ies/ies.solver.highs/1.7.2"),
    ("evaluator_finance", "artifacts/ies/ies.evaluator.finance/1.0.0"),
):
    _dest = _ASSEMBLE_TMP / _name
    assemble_official_plugin(MARKET_ROOT / _rel, _dest, market_root=MARKET_ROOT)
    OFFICIAL_PLUGIN_DIRS[_name] = _dest

# Expose executable wrapper for `ies_highs_solver.py` (replaces retired /usr/local/bin/ies-highs-solver)
OFFICIAL_HIGHS_SOLVER_SCRIPT = OFFICIAL_PLUGIN_DIRS["solver_highs"] / "ies_highs_solver.py"
os.chmod(OFFICIAL_HIGHS_SOLVER_SCRIPT, 0o755)
os.environ["PIES_OFFICIAL_HIGHS_SOLVER"] = str(OFFICIAL_HIGHS_SOLVER_SCRIPT)

# Put assembled generator dir FIRST on sys.path (its `_ies_shared/` is a strict superset of evaluator's)
for _dir_key in ("predictor_naive", "solver_highs", "evaluator_finance", "generator_highs_milp"):
    _d = str(OFFICIAL_PLUGIN_DIRS[_dir_key])
    if _d not in sys.path:
        sys.path.insert(0, _d)


def _convert_ast_node(node: Any) -> Any:
    """Recursively bridge `iesplan.modeling` AST nodes to `_ies_shared.modeling_ast` nodes."""
    if node is None:
        return None
    from _ies_shared import modeling_ast as shared_ast

    if isinstance(
        node,
        (
            shared_ast.NumberNode,
            shared_ast.RefNode,
            shared_ast.UnaryNode,
            shared_ast.BinaryNode,
            shared_ast.RelationAst,
            shared_ast.MathRelation,
            shared_ast.TimeIndexedRef,
        ),
    ):
        return node
    cls_name = type(node).__name__
    if cls_name == "NumberNode":
        return shared_ast.NumberNode(value=node.value)
    if cls_name == "RefNode":
        return shared_ast.RefNode(name=node.name, offset=node.offset)
    if cls_name == "UnaryNode":
        return shared_ast.UnaryNode(op=node.op, operand=_convert_ast_node(node.operand))
    if cls_name == "BinaryNode":
        return shared_ast.BinaryNode(
            op=node.op,
            left=_convert_ast_node(node.left),
            right=_convert_ast_node(node.right),
        )
    if cls_name == "TimeIndexedRef":
        return shared_ast.TimeIndexedRef(name=node.name, offset=node.offset)
    if cls_name == "RelationAst":
        return shared_ast.RelationAst(
            id=node.id,
            output=node.output,
            lhs_root=_convert_ast_node(node.lhs_root),
            rhs_root=_convert_ast_node(node.rhs_root),
            lhs_refs=tuple(_convert_ast_node(r) for r in node.lhs_refs),
            rhs_refs=tuple(_convert_ast_node(r) for r in node.rhs_refs),
        )
    if cls_name == "MathRelation":
        return shared_ast.MathRelation(
            id=node.id,
            output=node.output,
            ast=_convert_ast_node(node.ast),
            is_state_transition=bool(getattr(node, "is_state_transition", False)),
        )
    return node


def _convert_contribution(contrib: Any) -> Any:
    from _ies_shared.modeling_ast import DeviceMathContribution as SharedContrib
    from _ies_shared.modeling_ast import contribution_from_dict as shared_from_dict

    if isinstance(contrib, SharedContrib) or not hasattr(contrib, "contract_schema_id"):
        return contrib
    from iesplan.modeling import contribution_to_dict

    return shared_from_dict(contribution_to_dict(contrib))


def _convert_models(models: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if models is None:
        return None
    return {k: _convert_contribution(v) for k, v in models.items()}


def _convert_finance(finance: Any) -> Any:
    if finance is None:
        return None
    from _ies_shared.finance_types import (
        EffectiveFinanceConfig as SharedFinance,
    )
    from _ies_shared.finance_types import (
        EnergyPrice as SharedEnergyPrice,
    )
    from _ies_shared.finance_types import (
        effective_finance_from_frozen,
    )

    if isinstance(finance, SharedFinance):
        return finance
    if hasattr(finance, "to_dict"):
        try:
            return effective_finance_from_frozen(finance.to_dict())
        except Exception:
            # Handle intentionally tampered EnergyPrice (e.g. kind="weird_kind") in negative tests
            import copy
            from types import MappingProxyType

            tampered_kinds: dict[str, str] = {}
            patched_prices = {}
            for k, p in finance.energy_prices.items():
                if getattr(p, "kind", None) not in ("constant", "time_series", "monthly_daily"):
                    tampered_kinds[k] = str(p.kind)
                    p_copy = copy.copy(p)
                    object.__setattr__(p_copy, "kind", "constant")
                    patched_prices[k] = p_copy
                else:
                    patched_prices[k] = p
            f_copy = copy.copy(finance)
            object.__setattr__(f_copy, "energy_prices", MappingProxyType(patched_prices))
            converted = effective_finance_from_frozen(f_copy.to_dict())
            if tampered_kinds:
                new_prices = dict(converted.energy_prices)
                for k, bad_kind in tampered_kinds.items():
                    p = copy.copy(new_prices[k])
                    assert isinstance(p, SharedEnergyPrice)
                    object.__setattr__(p, "kind", bad_kind)
                    new_prices[k] = p
                c_copy = copy.copy(converted)
                object.__setattr__(c_copy, "energy_prices", MappingProxyType(new_prices))
                return c_copy
            return converted
    if isinstance(finance, Mapping):
        return effective_finance_from_frozen(finance)
    return finance


def _convert_evaluation(evaluation: Any) -> Any:
    if evaluation is None:
        return None
    from _ies_shared.finance_types import EvaluationInput as SharedEval

    if isinstance(evaluation, SharedEval):
        return evaluation
    if isinstance(evaluation, Mapping):
        return SharedEval.from_frozen(evaluation)
    if hasattr(evaluation, "to_dict"):
        return SharedEval.from_frozen(evaluation.to_dict())
    from iesplan.finance import maintenance_term_to_dict

    comp = evaluation.comparison
    comp_dict = comp.to_dict() if hasattr(comp, "to_dict") else {"mode": "absolute"}
    frozen = {
        "evaluation_years": evaluation.evaluation_years,
        "construction_period": evaluation.construction_period,
        "operation_years": evaluation.operation_years,
        "discount_rate": evaluation.discount_rate,
        "construction_payments": [
            {"t": p.t, "ratio": str(p.ratio)} for p in evaluation.construction_payments
        ],
        "maintenance_expenses": [
            {
                "year": m.year,
                "amount": str(m.amount),
                "currency": m.currency,
                "terms": [maintenance_term_to_dict(t) for t in m.terms],
            }
            for m in evaluation.maintenance_expenses
        ],
        "comparison": comp_dict,
    }
    return SharedEval.from_frozen(frozen)


def _convert_artifact(artifact: Any) -> Any:
    from _ies_shared.assembly_graph import ValidatedAssemblyArtifact as SharedArtifact
    from _ies_shared.stage_io import artifact_from_frozen

    if isinstance(artifact, SharedArtifact):
        return artifact
    if hasattr(artifact, "canonical_text") and hasattr(artifact, "receipt"):
        r = artifact.receipt
        r_dict = r.to_dict() if hasattr(r, "to_dict") else dict(r)
        return artifact_from_frozen({"canonical_text": artifact.canonical_text, "receipt": r_dict})
    return artifact


def _convert_config(config: Any) -> Any:
    from _ies_shared.stage_io import CalculationConfig as SharedCalcConfig

    if isinstance(config, SharedCalcConfig):
        return config
    if hasattr(config, "to_dict"):
        return SharedCalcConfig.from_frozen(config.to_dict())
    if isinstance(config, Mapping):
        return SharedCalcConfig.from_frozen(config)
    return config


def _convert_bundle_to_backend(bundle: Any) -> Any:
    """Bridge `_ies_shared.stage_io.SolverBundle` to `iesplan.computation.bundle.SolverBundle`."""
    from iesplan.computation.bundle import (
        SolverBundle as BackendBundle,
    )
    from iesplan.computation.bundle import (
        SolverBundleManifest as BackendManifest,
    )
    from iesplan.core.content import GeneratedContent, MemoryContent

    if isinstance(bundle, BackendBundle):
        return bundle
    m = bundle.manifest
    m_dict = m.to_dict()
    backend_manifest = BackendManifest(
        schema=m_dict["schema"],
        schema_version=m_dict["schema_version"],
        bundle=m_dict["bundle"],
        inputs=tuple(m_dict["inputs"]),
        outputs=tuple(m_dict["outputs"]),
        extensions=m_dict["extensions"],
    )
    backend_files: dict[str, Any] = {}
    for rel, content in bundle.files.items():
        if isinstance(content, (MemoryContent, GeneratedContent)):
            backend_files[rel] = content
        elif hasattr(content, "iter_chunks"):
            backend_files[rel] = GeneratedContent(content.iter_chunks)
        else:
            backend_files[rel] = MemoryContent(bytes(content))
    return BackendBundle(manifest=backend_manifest, files=backend_files)


def _bridged_generate_highs_bundle_wrap(
    orig_generate: Any,
    artifact: Any,
    models: Any,
    materialized: Any,
    finance: Any,
    config: Any,
    evaluation: Any,
    **kwargs: Any,
) -> Any:
    raw = orig_generate(
        _convert_artifact(artifact),
        _convert_models(models),
        materialized,
        _convert_finance(finance),
        _convert_config(config),
        _convert_evaluation(evaluation),
        **kwargs,
    )
    return _convert_bundle_to_backend(raw)


def _wrap_bridge_module(target_mod: types.ModuleType) -> types.ModuleType:
    """Create a thin proxy module bridging `iesplan` domain objects -> `_ies_shared` types."""
    proxy = types.ModuleType(target_mod.__name__)
    proxy.__dict__.update(target_mod.__dict__)
    return proxy


def _install_official_suite_test_bridge() -> None:
    """Wire migrated official-suite tests to the real assembled plugins in `market/artifacts/ies/`."""
    import forward_evaluator
    import iesplan.computation as comp_pkg
    import iesplan.computation.generators as gen_pkg
    import iesplan.computation.predictors as pred_pkg
    import iesplan.finance as fin_pkg
    from _ies_shared import errors as shared_errors
    from iesplan.computation.errors import ComputationUnavailableError as BackendUnavailableError
    from iesplan.core.units import UnitError as BackendUnitError
    from stage_testkit import (
        OFFICIAL_NAIVE_PREDICTOR,
        OFFICIAL_NAIVE_PREDICTOR_REF,
        get_official_generator_descriptor,
    )

    comp_pkg.NAIVE_PREDICTOR = OFFICIAL_NAIVE_PREDICTOR  # type: ignore[attr-defined]
    comp_pkg.NAIVE_PREDICTOR_REF = OFFICIAL_NAIVE_PREDICTOR_REF  # type: ignore[attr-defined]
    pred_pkg.NAIVE_PREDICTOR = OFFICIAL_NAIVE_PREDICTOR  # type: ignore[attr-defined]
    pred_pkg.NAIVE_PREDICTOR_REF = OFFICIAL_NAIVE_PREDICTOR_REF  # type: ignore[attr-defined]

    # Unify error classes in test process so pytest.raises(iesplan...ComputationUnavailableError) matches
    shared_errors.ComputationUnavailableError = BackendUnavailableError  # type: ignore[misc]
    shared_errors.UnitError = BackendUnitError  # type: ignore[misc]

    # Import all assembled milp submodules
    submods = {}
    for sub in (
        "acceleration",
        "bound_inference",
        "compiler_ir",
        "demand",
        "highs_milp",
        "linear",
        "matrix",
        "mps",
        "parameters",
        "project",
        "relation_storage",
        "sources",
        "templates",
    ):
        submods[sub] = importlib.import_module(f"milp.{sub}")

    # Patch shared error references inside already-imported milp modules
    for mod in submods.values():
        if hasattr(mod, "ComputationUnavailableError"):
            mod.ComputationUnavailableError = BackendUnavailableError
        if hasattr(mod, "UnitError"):
            mod.UnitError = BackendUnitError

    # Wrap linear lowering functions to accept `iesplan.modeling` AST nodes
    lin = submods["linear"]
    _orig_lower_expr = lin.lower_expression
    _orig_lower_rel = lin.lower_relation
    _orig_lower_mutex = lin.lower_mutex
    _orig_lower_plan_expr = lin.lower_planning_expression
    _orig_lower_plan_cons = lin.lower_planning_constraint

    def _bridged_lower_expr(node: Any, *args: Any, **kwargs: Any) -> Any:
        return _orig_lower_expr(_convert_ast_node(node), *args, **kwargs)

    def _bridged_lower_rel(rel: Any, *args: Any, **kwargs: Any) -> Any:
        return _orig_lower_rel(_convert_ast_node(rel), *args, **kwargs)

    lin_proxy = _wrap_bridge_module(lin)
    lin_proxy.lower_expression = _bridged_lower_expr  # type: ignore[attr-defined]
    lin_proxy.lower_relation = _bridged_lower_rel  # type: ignore[attr-defined]
    lin_proxy.lower_mutex = _orig_lower_mutex  # type: ignore[attr-defined]
    lin_proxy.lower_planning_expression = _orig_lower_plan_expr  # type: ignore[attr-defined]
    lin_proxy.lower_planning_constraint = _orig_lower_plan_cons  # type: ignore[attr-defined]
    submods["linear"] = lin_proxy

    # Wrap templates.compile_technical / bind_technical
    tmpl = submods["templates"]
    _orig_compile_tech = tmpl.compile_technical

    def _bridged_compile_technical(relation: Any, *args: Any, **kwargs: Any) -> Any:
        return _orig_compile_tech(_convert_ast_node(relation), *args, **kwargs)

    tmpl_proxy = _wrap_bridge_module(tmpl)
    tmpl_proxy.compile_technical = _bridged_compile_technical  # type: ignore[attr-defined]
    submods["templates"] = tmpl_proxy

    # Wrap project builders
    proj = submods["project"]
    _orig_build_proj = proj.build_project_model
    _orig_build_proj_facts = proj.build_project_model_with_facts
    _orig_build_pkg = proj.build_project_model_package
    _orig_new_builder = proj._new_builder
    _orig_step_series = proj.step_series_declarations

    def _bridged_build_project_model(artifact: Any, models: Any, materialized: Any, finance: Any, *args: Any, **kwargs: Any) -> Any:
        if len(args) >= 2:
            args = (args[0], _convert_evaluation(args[1]), *args[2:])
        if "evaluation" in kwargs:
            kwargs["evaluation"] = _convert_evaluation(kwargs["evaluation"])
        return _orig_build_proj(
            _convert_artifact(artifact),
            _convert_models(models),
            materialized,
            _convert_finance(finance),
            *args,
            **kwargs,
        )

    def _bridged_build_project_model_with_facts(artifact: Any, models: Any, materialized: Any, finance: Any, *args: Any, **kwargs: Any) -> Any:
        if len(args) >= 2:
            args = (args[0], _convert_evaluation(args[1]), *args[2:])
        if "evaluation" in kwargs:
            kwargs["evaluation"] = _convert_evaluation(kwargs["evaluation"])
        return _orig_build_proj_facts(
            _convert_artifact(artifact),
            _convert_models(models),
            materialized,
            _convert_finance(finance),
            *args,
            **kwargs,
        )

    def _bridged_build_project_model_package(artifact: Any, models: Any, materialized: Any, finance: Any, *args: Any, **kwargs: Any) -> Any:
        if len(args) >= 2:
            args = (args[0], _convert_evaluation(args[1]), *args[2:])
        if "evaluation" in kwargs:
            kwargs["evaluation"] = _convert_evaluation(kwargs["evaluation"])
        return _orig_build_pkg(
            _convert_artifact(artifact),
            _convert_models(models),
            materialized,
            _convert_finance(finance),
            *args,
            **kwargs,
        )

    def _bridged_new_builder(artifact: Any, models: Any, materialized: Any, finance: Any, *args: Any, **kwargs: Any) -> Any:
        if len(args) >= 2:
            args = (args[0], _convert_evaluation(args[1]), *args[2:])
        if "evaluation" in kwargs:
            kwargs["evaluation"] = _convert_evaluation(kwargs["evaluation"])
        return _orig_new_builder(
            _convert_artifact(artifact),
            _convert_models(models),
            materialized,
            _convert_finance(finance),
            *args,
            **kwargs,
        )

    _OrigProjectBuilder = proj._ProjectBuilder

    class _BridgedProjectBuilder(_OrigProjectBuilder):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            if "models" in kwargs:
                kwargs["models"] = _convert_models(kwargs["models"])
            if "finance" in kwargs:
                kwargs["finance"] = _convert_finance(kwargs["finance"])
            if "evaluation" in kwargs:
                kwargs["evaluation"] = _convert_evaluation(kwargs["evaluation"])
            super().__init__(*args, **kwargs)

    def _bridged_step_series_declarations(artifact: Any, models: Any, materialized: Any, finance: Any, evaluation: Any, **kwargs: Any) -> Any:
        return _orig_step_series(
            _convert_artifact(artifact),
            _convert_models(models),
            materialized,
            _convert_finance(finance),
            _convert_evaluation(evaluation),
            **kwargs,
        )

    proj.build_project_model = _bridged_build_project_model  # type: ignore[attr-defined]
    proj.build_project_model_with_facts = _bridged_build_project_model_with_facts  # type: ignore[attr-defined]
    proj.build_project_model_package = _bridged_build_project_model_package  # type: ignore[attr-defined]
    proj._new_builder = _bridged_new_builder  # type: ignore[attr-defined]
    proj._ProjectBuilder = _BridgedProjectBuilder  # type: ignore[attr-defined]
    proj.step_series_declarations = _bridged_step_series_declarations  # type: ignore[attr-defined]
    submods["project"] = proj

    # Wrap demand.monotone_demand_meters to accept backend EffectiveFinanceConfig
    dem = submods["demand"]
    _orig_monotone = dem.monotone_demand_meters

    def _bridged_monotone_demand_meters(doc: Any, finance: Any, *args: Any, **kwargs: Any) -> Any:
        return _orig_monotone(doc, _convert_finance(finance), *args, **kwargs)

    dem_proxy = _wrap_bridge_module(dem)
    dem_proxy.monotone_demand_meters = _bridged_monotone_demand_meters  # type: ignore[attr-defined]
    submods["demand"] = dem_proxy

    # Wrap highs_milp
    hm = submods["highs_milp"]
    _orig_generate = hm.generate_highs_bundle
    official_desc = get_official_generator_descriptor()

    def _bridged_generate_highs_bundle(artifact: Any, models: Any, materialized: Any, finance: Any, config: Any, evaluation: Any, **kwargs: Any) -> Any:
        return _bridged_generate_highs_bundle_wrap(
            _orig_generate,
            artifact,
            models,
            materialized,
            finance,
            config,
            evaluation,
            **kwargs,
        )

    class _BridgedHighsMilpProvider:
        __slots__ = ()

        @property
        def descriptor(self) -> Any:
            return official_desc

        @property
        def ref(self) -> str:
            return official_desc.ref

        def available(self) -> bool:
            return True

        def generate(self, artifact: Any, models: Any, materialized: Any, finance: Any, config: Any, evaluation: Any, **kwargs: Any) -> Any:
            return _bridged_generate_highs_bundle(artifact, models, materialized, finance, config, evaluation, **kwargs)

        def generate_with_stop(self, artifact: Any, models: Any, materialized: Any, finance: Any, config: Any, evaluation: Any, *, stop: Any = None) -> Any:
            return _bridged_generate_highs_bundle(artifact, models, materialized, finance, config, evaluation, stop=stop)

    bridged_provider = _BridgedHighsMilpProvider()
    hm_proxy = _wrap_bridge_module(hm)
    hm_proxy.DESCRIPTOR = official_desc  # type: ignore[attr-defined]
    hm_proxy.generate_highs_bundle = _bridged_generate_highs_bundle  # type: ignore[attr-defined]
    hm_proxy.HighsMilpProvider = _BridgedHighsMilpProvider  # type: ignore[attr-defined]
    hm_proxy.HIGHS_MILP_PROVIDER = bridged_provider  # type: ignore[attr-defined]
    submods["highs_milp"] = hm_proxy

    # Register test-only aliases under `iesplan.computation.generators.<submod>` for migrated tests
    for sub_name, mod_obj in submods.items():
        sys.modules[f"iesplan.computation.generators.{sub_name}"] = mod_obj
        setattr(gen_pkg, sub_name, mod_obj)

    for attr_name, val in (
        ("HIGHS_MILP_PROVIDER", bridged_provider),
        ("HighsMilpProvider", _BridgedHighsMilpProvider),
        ("DESCRIPTOR", official_desc),
        ("generate_highs_bundle", _bridged_generate_highs_bundle),
        ("build_project_model", _bridged_build_project_model),
        ("build_project_model_with_facts", _bridged_build_project_model_with_facts),
        ("SparseModel", submods["matrix"].SparseModel),
        ("iter_mps_chunks", submods["mps"].iter_mps_chunks),
        ("write_mps", submods["mps"].write_mps),
        ("lower_expression", _bridged_lower_expr),
        ("lower_relation", _bridged_lower_rel),
        ("lower_mutex", _orig_lower_mutex),
        ("lower_planning_expression", _orig_lower_plan_expr),
        ("lower_planning_constraint", _orig_lower_plan_cons),
        ("LoweredRelation", lin.LoweredRelation),
        ("LoweringUnsupportedError", lin.LoweringUnsupportedError),
        ("LinearConstraint", lin.LinearConstraint),
        ("LinearExpression", lin.LinearExpression),
        ("LinearModel", lin.LinearModel),
        ("LinearVariable", lin.LinearVariable),
        ("EPIGRAPHS_PATH", hm.EPIGRAPHS_PATH),
        ("GENERATOR_REF", hm.GENERATOR_REF),
        ("PARAMETERS_PATH", hm.PARAMETERS_PATH),
        ("RECORDS_PATH", hm.RECORDS_PATH),
        ("SOLVER_REF", hm.SOLVER_REF),
    ):
        setattr(gen_pkg, attr_name, val)
        setattr(comp_pkg, attr_name, val)

    # Wrap forward_evaluator.evaluate_forward_finance -> iesplan.finance.forward (test-only!)
    _orig_fwd = forward_evaluator.evaluate_forward_finance

    def _bridged_evaluate_forward_finance(solution: Any, *, artifact: Any, finance: Any, evaluation: Any, materialized: Any = None, device_models: Any = None, **kwargs: Any) -> Any:
        return _orig_fwd(
            solution,
            artifact=_convert_artifact(artifact),
            finance=_convert_finance(finance),
            evaluation=_convert_evaluation(evaluation),
            materialized=materialized,
            device_models=device_models,
            **kwargs,
        )

    fwd_proxy = _wrap_bridge_module(forward_evaluator)
    fwd_proxy.evaluate_forward_finance = _bridged_evaluate_forward_finance  # type: ignore[attr-defined]
    sys.modules["iesplan.finance.forward"] = fwd_proxy
    fin_pkg.forward = fwd_proxy  # type: ignore[attr-defined]
    fin_pkg.FINANCIAL_EVALUATION_SCHEMA = forward_evaluator.FINANCIAL_EVALUATION_SCHEMA  # type: ignore[attr-defined]
    fin_pkg.FINANCIAL_EVALUATION_VERSION = forward_evaluator.FINANCIAL_EVALUATION_VERSION  # type: ignore[attr-defined]
    fin_pkg.evaluate_forward_finance = _bridged_evaluate_forward_finance  # type: ignore[attr-defined]


_install_official_suite_test_bridge()


def _sigkill_spawn_child(conn: Any) -> None:
    """Test helper simulating abrupt child termination (e.g. OOM SIGKILL) before pipe send."""
    conn.close()
    os.kill(os.getpid(), 9)
