"""Pytest harness for the official pIES computation suite (`market/artifacts/ies/*`).

Assembles all 4 official stage plugins via `pies_market.official_suite.assemble_official_plugin`
and normalizes `iesplan` domain inputs via `iesplan.computation.stage_inputs.build_normalized_stage_input`
so every regression test in `market/tests/official_suite/` executes the actual 1.3.0 zero-SDK
plugins against canonical flat `/work/in` JSON inputs.
"""

from __future__ import annotations

import atexit
import copy
import importlib
import json
import os
import shutil
import sys
import tempfile
import types
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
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
BACKEND_ROOT = REPO_ROOT / "backend"
BACKEND_TESTS_ROOT = BACKEND_ROOT / "tests"
OFFICIAL_SHARED_ROOT = MARKET_ROOT / "official_shared"

for _p in (
    str(OFFICIAL_SHARED_ROOT),
    str(MARKET_ROOT),
    str(BACKEND_ROOT),
    str(BACKEND_TESTS_ROOT),
    str(_THIS_DIR),
):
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

OFFICIAL_HIGHS_SOLVER_SCRIPT = OFFICIAL_PLUGIN_DIRS["solver_highs"] / "ies_highs_solver.py"
os.chmod(OFFICIAL_HIGHS_SOLVER_SCRIPT, 0o755)
os.environ["PIES_OFFICIAL_HIGHS_SOLVER"] = str(OFFICIAL_HIGHS_SOLVER_SCRIPT)

for _dir_key in ("predictor_naive", "solver_highs", "evaluator_finance", "generator_highs_milp"):
    _d = str(OFFICIAL_PLUGIN_DIRS[_dir_key])
    if _d not in sys.path:
        sys.path.insert(0, _d)


def _ast_node_to_plugin(node: Any) -> Any:
    """Convert `iesplan.modeling` AST node into `milp.normalized_input` AST node."""
    if node is None:
        return None
    from milp import normalized_input as ni

    if isinstance(
        node,
        (
            ni.NumberNode,
            ni.RefNode,
            ni.UnaryNode,
            ni.BinaryNode,
            ni.RelationAst,
            ni.MathRelation,
            ni.TimeIndexedRef,
        ),
    ):
        return node
    cls_name = type(node).__name__
    if cls_name == "NumberNode":
        return ni.NumberNode(value=node.value)
    if cls_name == "RefNode":
        return ni.RefNode(name=node.name, offset=node.offset)
    if cls_name == "UnaryNode":
        return ni.UnaryNode(op=node.op, operand=_ast_node_to_plugin(node.operand))
    if cls_name == "BinaryNode":
        return ni.BinaryNode(
            op=node.op,
            left=_ast_node_to_plugin(node.left),
            right=_ast_node_to_plugin(node.right),
        )
    if cls_name == "TimeIndexedRef":
        return ni.TimeIndexedRef(name=node.name, offset=node.offset)
    if cls_name == "RelationAst":
        return ni.RelationAst(
            id=node.id,
            output=node.output,
            lhs_root=_ast_node_to_plugin(node.lhs_root),
            rhs_root=_ast_node_to_plugin(node.rhs_root),
            lhs_refs=tuple(_ast_node_to_plugin(r) for r in node.lhs_refs),
            rhs_refs=tuple(_ast_node_to_plugin(r) for r in node.rhs_refs),
        )
    if cls_name == "MathRelation":
        return ni.MathRelation(
            id=node.id,
            output=node.output,
            ast=_ast_node_to_plugin(node.ast),
            is_state_transition=bool(getattr(node, "is_state_transition", False)),
        )
    return node


def _coerce_evaluation(evaluation: Any) -> Any:
    from iesplan.finance import EvaluationInput

    if isinstance(evaluation, EvaluationInput):
        return evaluation
    if isinstance(evaluation, Mapping):
        return EvaluationInput.from_frozen(evaluation)
    if hasattr(evaluation, "to_dict"):
        return EvaluationInput.from_frozen(evaluation.to_dict())
    from iesplan.finance import maintenance_term_to_dict

    comp = evaluation.comparison
    comp_dict = comp.to_dict() if hasattr(comp, "to_dict") else {"mode": "absolute"}
    return EvaluationInput.from_frozen(
        {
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
    )


def _normalize_inputs(
    artifact: Any,
    models: Any,
    materialized: Any,
    finance: Any,
    config: Any = None,
    evaluation: Any = None,
    *,
    include_planning_compiled: bool = True,
) -> dict[str, Any]:
    """Normalize `iesplan` domain objects via `stage_inputs.build_normalized_stage_input`."""
    from types import MappingProxyType

    from iesplan.computation.stage_inputs import build_normalized_stage_input
    from iesplan.finance import EffectiveFinanceConfig

    if isinstance(artifact, Mapping):
        if "canonical_text" in artifact:
            rcpt = artifact.get("receipt") or {}
            artifact_obj: Any = SimpleNamespace(
                canonical_text=artifact["canonical_text"],
                receipt=SimpleNamespace(to_dict=lambda r=rcpt: dict(r)),
            )
        else:
            artifact_obj = SimpleNamespace(
                canonical_text=json.dumps(artifact),
                receipt=SimpleNamespace(to_dict=lambda: {"system_equations": {}}),
            )
    else:
        artifact_obj = artifact

    eval_obj = _coerce_evaluation(evaluation)
    if isinstance(finance, Mapping):
        finance_obj = EffectiveFinanceConfig.from_dict(finance)
    else:
        finance_obj = finance

    tampered_kinds: dict[str, str] = {}
    unsupported_rules: dict[str, Any] = {}
    if not hasattr(finance_obj, "to_dict"):
        raise TypeError(f"Unsupported finance object: {type(finance_obj)}")
    from iesplan.finance import EffectiveFinanceConfig

    if not isinstance(finance_obj, EffectiveFinanceConfig):
        finance_obj = EffectiveFinanceConfig.from_dict(finance_obj.to_dict())
    patched_finance = finance_obj

    if finance_obj is not None and hasattr(finance_obj, "energy_prices"):
        patched_prices = {}
        need_price_patch = False
        for k, p in finance_obj.energy_prices.items():
            if getattr(p, "kind", None) not in ("constant", "time_series", "monthly_daily"):
                tampered_kinds[k] = str(p.kind)
                p_copy = copy.copy(p)
                object.__setattr__(p_copy, "kind", "constant")
                patched_prices[k] = p_copy
                need_price_patch = True
            else:
                patched_prices[k] = p
        patched_rules = {}
        need_rule_patch = False
        for rk, rv in finance_obj.tax_rules.items():
            if not hasattr(rv, "to_dict"):
                unsupported_rules[rk] = {"kind": getattr(rv, "kind", "unsupported_test_rule")}
                need_rule_patch = True
            else:
                patched_rules[rk] = rv
        if need_price_patch or need_rule_patch:
            patched_finance = copy.copy(finance_obj)
            if need_price_patch:
                object.__setattr__(patched_finance, "energy_prices", MappingProxyType(patched_prices))
            if need_rule_patch:
                object.__setattr__(patched_finance, "tax_rules", MappingProxyType(patched_rules))

    from iesplan.modeling import DeviceMathContribution as BackendContrib

    norm_models = {
        k: (
            m
            if isinstance(m, (Mapping, BackendContrib))
            else {
                "schema": "ies.modeling.contribution",
                "schema_version": "1.0.0",
                "device_id": m.device_id,
                "equation_ast": {"id": "ies.equation.ast", "version": "1.0.0"},
                "variables": {
                    vk: {
                        "kind": vv.kind,
                        "unit": vv.unit,
                        "value": getattr(vv, "value", None),
                        "valid_range": {"minimum": None, "maximum": None},
                        "is_state": bool(getattr(vv, "is_state", False)),
                    }
                    for vk, vv in m.variables.items()
                },
                "interfaces": dict(getattr(m, "interfaces", {}) or {}),
                "relations": list(getattr(m, "relations", ()) or ()),
                "states": list(getattr(m, "states", ()) or ()),
                "results": [],
            }
        )
        for k, m in (models or {}).items()
    }

    req, _files = build_normalized_stage_input(
        artifact=artifact_obj,
        models=norm_models,
        materialized=materialized,
        finance=patched_finance,
        evaluation=eval_obj,
        config=config,
        parameters=config.slot_options("generator") if config is not None else {},
        inline_series=True,
        include_planning_compiled=include_planning_compiled,
    )
    for k, bad_kind in tampered_kinds.items():
        req["finance"]["energy_prices"][k]["kind"] = bad_kind
    for rk, bad_rule in unsupported_rules.items():
        req["finance"]["tax_rules"][rk] = bad_rule
    return req


def _convert_bundle_to_backend(bundle: Any) -> Any:
    """Bridge `milp.normalized_input.SolverBundle` to `iesplan.computation.bundle.SolverBundle`."""
    from iesplan.computation.bundle import (
        SolverBundle as BackendBundle,
    )
    from iesplan.computation.bundle import (
        SolverBundleManifest as BackendManifest,
    )
    from iesplan.core.content import GeneratedContent, MemoryContent

    if isinstance(bundle, BackendBundle):
        return bundle
    m_dict = bundle.manifest.to_dict()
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


def _wrap_proxy(target_mod: types.ModuleType) -> types.ModuleType:
    proxy = types.ModuleType(target_mod.__name__)
    proxy.__dict__.update(target_mod.__dict__)
    return proxy


def _install_official_suite_test_bridge() -> None:
    """Wire migrated official-suite tests to the real assembled 1.3.0 plugins."""
    import forward_evaluator
    import iesplan.computation as comp_pkg
    import iesplan.computation.generators as gen_pkg
    import iesplan.computation.predictors as pred_pkg
    import iesplan.finance as fin_pkg
    from iesplan.computation.errors import ComputationUnavailableError as BackendUnavailableError
    from iesplan.core.units import UnitError as BackendUnitError
    from milp import normalized_input as ni
    from stage_testkit import (
        OFFICIAL_NAIVE_PREDICTOR,
        OFFICIAL_NAIVE_PREDICTOR_REF,
        get_official_generator_descriptor,
    )

    comp_pkg.NAIVE_PREDICTOR = OFFICIAL_NAIVE_PREDICTOR  # type: ignore[attr-defined]
    comp_pkg.NAIVE_PREDICTOR_REF = OFFICIAL_NAIVE_PREDICTOR_REF  # type: ignore[attr-defined]
    pred_pkg.NAIVE_PREDICTOR = OFFICIAL_NAIVE_PREDICTOR  # type: ignore[attr-defined]
    pred_pkg.NAIVE_PREDICTOR_REF = OFFICIAL_NAIVE_PREDICTOR_REF  # type: ignore[attr-defined]

    ni.ComputationUnavailableError = BackendUnavailableError  # type: ignore[misc]
    ni.UnitError = BackendUnitError  # type: ignore[misc]

    submods = {
        sub: importlib.import_module(f"milp.{sub}")
        for sub in (
            "acceleration",
            "bound_inference",
            "compiler_ir",
            "demand",
            "highs_milp",
            "linear",
            "matrix",
            "mps",
            "normalized_input",
            "parameters",
            "project",
            "relation_storage",
            "sources",
            "templates",
        )
    }
    for mod in submods.values():
        if hasattr(mod, "ComputationUnavailableError"):
            mod.ComputationUnavailableError = BackendUnavailableError
        if hasattr(mod, "UnitError"):
            mod.UnitError = BackendUnitError

    lin = submods["linear"]
    _orig_lower_expr = lin.lower_expression
    _orig_lower_rel = lin.lower_relation

    lin_proxy = _wrap_proxy(lin)
    lin_proxy.lower_expression = lambda node, *a, **kw: _orig_lower_expr(_ast_node_to_plugin(node), *a, **kw)  # type: ignore[attr-defined]
    lin_proxy.lower_relation = lambda rel, *a, **kw: _orig_lower_rel(_ast_node_to_plugin(rel), *a, **kw)  # type: ignore[attr-defined]
    submods["linear"] = lin_proxy

    tmpl = submods["templates"]
    _orig_compile_tech = tmpl.compile_technical
    tmpl_proxy = _wrap_proxy(tmpl)
    tmpl_proxy.compile_technical = lambda rel, *a, **kw: _orig_compile_tech(_ast_node_to_plugin(rel), *a, **kw)  # type: ignore[attr-defined]
    submods["templates"] = tmpl_proxy

    proj = submods["project"]

    def _split_cfg_eval(args: tuple[Any, ...], kwargs: dict[str, Any]) -> tuple[Any, Any]:
        config = kwargs.get("config")
        evaluation = kwargs.get("evaluation")
        if len(args) >= 2:
            config, evaluation = args[0], args[1]
        elif len(args) == 1:
            if hasattr(args[0], "slot_options"):
                config = args[0]
            else:
                evaluation = args[0]
        return config, evaluation

    def _build_proj(artifact: Any, models: Any, materialized: Any, finance: Any, *args: Any, **kwargs: Any) -> Any:
        config, evaluation = _split_cfg_eval(args, kwargs)
        req = _normalize_inputs(artifact, models, materialized, finance, config, evaluation)
        return proj.build_project_model_from_normalized(req)

    def _build_proj_facts(artifact: Any, models: Any, materialized: Any, finance: Any, *args: Any, **kwargs: Any) -> Any:
        config, evaluation = _split_cfg_eval(args, kwargs)
        req = _normalize_inputs(artifact, models, materialized, finance, config, evaluation)
        return proj.build_project_model_with_facts_from_normalized(req)

    def _build_pkg(artifact: Any, models: Any, materialized: Any, finance: Any, *args: Any, **kwargs: Any) -> Any:
        config, evaluation = _split_cfg_eval(args, kwargs)
        req = _normalize_inputs(artifact, models, materialized, finance, config, evaluation)
        return proj.build_project_model_package_from_normalized(
            req, stop=kwargs.get("stop"), epigraphs=kwargs.get("epigraphs")
        )

    def _new_builder(artifact: Any, models: Any, materialized: Any, finance: Any, *args: Any, **kwargs: Any) -> Any:
        config, evaluation = _split_cfg_eval(args, kwargs)
        req = _normalize_inputs(artifact, models, materialized, finance, config, evaluation)
        return proj._new_builder_from_normalized(req, stop=kwargs.get("stop"))

    def _step_series(artifact: Any, models: Any, materialized: Any, finance: Any, evaluation: Any, **kwargs: Any) -> Any:
        req = _normalize_inputs(artifact, models, materialized, finance, None, evaluation)
        return proj.step_series_declarations_from_normalized(req)

    def _fin_comp_decls(finance: Any) -> Any:
        fin_view = ni.build_finance_view(finance.to_dict()) if hasattr(finance, "to_dict") else finance
        return proj.finance_component_declarations_from_normalized(fin_view)

    def _to_internal(value: Any, unit: str) -> float:
        from iesplan.units import to_internal

        return float(to_internal(float(value), unit))

    _orig_pb = proj._ProjectBuilder

    def _pb_compat(*args: Any, **kwargs: Any) -> Any:
        if "time_axis" in kwargs and "units" in kwargs:
            return _orig_pb(*args, **kwargs)
        doc = kwargs["doc"]
        raw_models = kwargs["models"]
        models = {
            k: (
                m
                if not isinstance(m, SimpleNamespace)
                else {
                    "schema": "ies.modeling.contribution",
                    "schema_version": "1.0.0",
                    "device_id": m.device_id,
                    "equation_ast": {"id": "ies.equation.ast", "version": "1.0.0"},
                    "variables": {
                        vk: {
                            "kind": vv.kind,
                            "unit": vv.unit,
                            "value": vv.value,
                            "valid_range": {"minimum": None, "maximum": None},
                            "is_state": False,
                        }
                        for vk, vv in m.variables.items()
                    },
                    "interfaces": dict(getattr(m, "interfaces", {}) or {}),
                    "relations": list(getattr(m, "relations", ()) or ()),
                    "states": list(getattr(m, "states", ()) or ()),
                    "results": [],
                }
            )
            for k, m in raw_models.items()
        }
        series = kwargs.get("series") or ()
        prices = kwargs.get("prices") or ()
        finance = kwargs["finance"]
        evaluation = kwargs["evaluation"]
        stop = kwargs.get("stop")
        artifact = SimpleNamespace(
            canonical_text=json.dumps(doc),
            receipt=SimpleNamespace(
                to_dict=lambda: {"system_equations": doc.get("system_equations") or {}}
            ),
        )
        mat = SimpleNamespace(
            operation_years=evaluation.operation_years,
            series=tuple(series),
            prices=tuple(prices),
            pending_predict=(),
        )
        has_unresolved_baseline = any(
            c.get("type") == "amount_relation"
            and any(
                r.get("kind") == "baseline"
                and r.get("id") not in getattr(evaluation.comparison, "facts", {})
                for r in (c.get("references") or {}).values()
            )
            for c in ((doc.get("planning") or {}).get("constraints") or {}).values()
        )
        req = _normalize_inputs(
            artifact,
            models,
            mat,
            finance,
            None,
            evaluation,
            include_planning_compiled=not has_unresolved_baseline,
        )
        if "point_count" in kwargs and int(kwargs["point_count"]) == 0:
            req["time_axis"]["point_count"] = 0
        return proj._new_builder_from_normalized(req, stop=stop)

    proj.build_project_model = _build_proj  # type: ignore[attr-defined]
    proj.build_project_model_with_facts = _build_proj_facts  # type: ignore[attr-defined]
    proj.build_project_model_package = _build_pkg  # type: ignore[attr-defined]
    proj._new_builder = _new_builder  # type: ignore[attr-defined]
    proj._ProjectBuilder = _pb_compat  # type: ignore[attr-defined]
    proj.step_series_declarations = _step_series  # type: ignore[attr-defined]
    proj.finance_component_declarations = _fin_comp_decls  # type: ignore[attr-defined]
    proj._to_internal = _to_internal  # type: ignore[attr-defined]

    dem = submods["demand"]
    _orig_monotone = dem.monotone_demand_meters

    def _monotone(doc: Any, finance: Any, *args: Any, **kwargs: Any) -> Any:
        fin_view = ni.build_finance_view(finance.to_dict()) if hasattr(finance, "to_dict") else finance
        return _orig_monotone(doc, fin_view, *args, **kwargs)

    dem_proxy = _wrap_proxy(dem)
    dem_proxy.monotone_demand_meters = _monotone  # type: ignore[attr-defined]
    submods["demand"] = dem_proxy

    hm = submods["highs_milp"]
    official_desc = get_official_generator_descriptor()

    def _generate_bundle(
        artifact: Any,
        models: Any,
        materialized: Any,
        finance: Any,
        config: Any,
        evaluation: Any,
        **kwargs: Any,
    ) -> Any:
        req = _normalize_inputs(artifact, models, materialized, finance, config, evaluation)
        return _convert_bundle_to_backend(
            hm.generate_highs_bundle_from_normalized(
                req,
                parameters=req.get("parameters"),
                stop=kwargs.get("stop"),
            )
        )

    class _Provider:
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
            return _generate_bundle(artifact, models, materialized, finance, config, evaluation, **kwargs)

        def generate_with_stop(self, artifact: Any, models: Any, materialized: Any, finance: Any, config: Any, evaluation: Any, *, stop: Any = None) -> Any:
            return _generate_bundle(artifact, models, materialized, finance, config, evaluation, stop=stop)

    provider = _Provider()
    def _linear_conversion_for_unit(unit: str) -> tuple[float, float]:
        from iesplan.computation.stage_inputs import resolve_unit_spec

        spec = resolve_unit_spec(unit)
        return (float(spec["from_si_scale"]), float(spec["from_si_offset"]))

    hm_proxy = _wrap_proxy(hm)
    hm_proxy.DESCRIPTOR = official_desc  # type: ignore[attr-defined]
    hm_proxy.generate_highs_bundle = _generate_bundle  # type: ignore[attr-defined]
    hm_proxy.HighsMilpProvider = _Provider  # type: ignore[attr-defined]
    hm_proxy.HIGHS_MILP_PROVIDER = provider  # type: ignore[attr-defined]
    hm_proxy.linear_conversion_for_unit = _linear_conversion_for_unit  # type: ignore[attr-defined]
    submods["highs_milp"] = hm_proxy

    for sub_name, mod_obj in submods.items():
        sys.modules[f"iesplan.computation.generators.{sub_name}"] = mod_obj
        setattr(gen_pkg, sub_name, mod_obj)

    for attr_name, val in (
        ("HIGHS_MILP_PROVIDER", provider),
        ("HighsMilpProvider", _Provider),
        ("DESCRIPTOR", official_desc),
        ("generate_highs_bundle", _generate_bundle),
        ("build_project_model", _build_proj),
        ("build_project_model_with_facts", _build_proj_facts),
        ("SparseModel", submods["matrix"].SparseModel),
        ("iter_mps_chunks", submods["mps"].iter_mps_chunks),
        ("write_mps", submods["mps"].write_mps),
        ("lower_expression", lin_proxy.lower_expression),
        ("lower_relation", lin_proxy.lower_relation),
        ("lower_mutex", lin.lower_mutex),
        ("lower_planning_expression", lin.lower_planning_expression),
        ("lower_planning_constraint", lin.lower_planning_constraint),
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

    _orig_fwd = forward_evaluator.evaluate_forward_finance

    def _eval_fwd(
        solution: Any,
        *,
        artifact: Any,
        finance: Any,
        evaluation: Any,
        materialized: Any = None,
        device_models: Any = None,
        **kwargs: Any,
    ) -> Any:
        del kwargs
        req = _normalize_inputs(
            artifact,
            device_models or {},
            materialized,
            finance,
            None,
            evaluation,
            include_planning_compiled=False,
        )
        return _orig_fwd(solution, req)

    fwd_proxy = _wrap_proxy(forward_evaluator)
    fwd_proxy.evaluate_forward_finance = _eval_fwd  # type: ignore[attr-defined]
    sys.modules["iesplan.finance.forward"] = fwd_proxy
    fin_pkg.forward = fwd_proxy  # type: ignore[attr-defined]
    from ies_official_compute import finance_rules

    fin_pkg.FINANCIAL_EVALUATION_SCHEMA = forward_evaluator.FINANCIAL_EVALUATION_SCHEMA  # type: ignore[attr-defined]
    fin_pkg.FINANCIAL_EVALUATION_VERSION = forward_evaluator.FINANCIAL_EVALUATION_VERSION  # type: ignore[attr-defined]
    fin_pkg.evaluate_forward_finance = _eval_fwd  # type: ignore[attr-defined]
    fin_pkg.IRREvaluationStatus = finance_rules.IRREvaluationStatus  # type: ignore[attr-defined]
    fin_pkg.PaybackStatus = finance_rules.PaybackStatus  # type: ignore[attr-defined]
    fin_pkg.evaluate_project_investment = finance_rules.evaluate_project_investment  # type: ignore[attr-defined]


_install_official_suite_test_bridge()


def _sigkill_spawn_child(conn: Any) -> None:
    """Test helper simulating abrupt child termination (e.g. OOM SIGKILL) before pipe send."""
    conn.close()
    os.kill(os.getpid(), 9)
