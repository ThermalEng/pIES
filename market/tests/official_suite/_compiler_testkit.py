"""Test inputs for the official compiler and evaluator regressions."""

import json
from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any

from forward_evaluator import evaluate_forward_finance as evaluate_normalized_finance
from milp import highs_milp, normalized_input, project
from milp.demand import monotone_demand_meters as normalized_monotone_demand_meters
from milp.linear import lower_expression as lower_plugin_expression
from milp.linear import lower_relation as lower_plugin_relation
from milp.templates import compile_technical as compile_plugin_technical
from stage_testkit import get_official_generator_descriptor


def _coerce_evaluation(evaluation: Any) -> Any:
    from iesplan.finance import EvaluationInput

    if isinstance(evaluation, EvaluationInput):
        return evaluation
    if isinstance(evaluation, Mapping):
        return EvaluationInput.from_frozen(evaluation)
    if hasattr(evaluation, "to_dict"):
        return EvaluationInput.from_frozen(evaluation.to_dict())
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

    if not hasattr(finance_obj, "to_dict"):
        raise TypeError(f"Unsupported finance object: {type(finance_obj)}")
    if not isinstance(finance_obj, EffectiveFinanceConfig):
        finance_obj = EffectiveFinanceConfig.from_dict(finance_obj.to_dict())
    patched_finance = finance_obj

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



def _request(artifact, models, materialized, finance, evaluation, config=None):
    return _normalize_inputs(artifact, models, materialized, finance, config, evaluation)


def _split_input(args, config=None, evaluation=None):
    if len(args) == 2:
        return args
    if args:
        if hasattr(args[0], "slot_options"):
            config = args[0]
        else:
            evaluation = args[0]
    return config, evaluation


def _model_request(artifact, models, materialized, finance, args, config=None, evaluation=None):
    config, evaluation = _split_input(args, config, evaluation)
    return _request(artifact, models, materialized, finance, evaluation, config)


def build_project_model(artifact, models, materialized, finance, *args, config=None, evaluation=None):
    request = _model_request(artifact, models, materialized, finance, args, config, evaluation)
    return project.build_project_model_from_normalized(request)


def build_project_model_with_facts(artifact, models, materialized, finance, *args, config=None, evaluation=None):
    request = _model_request(artifact, models, materialized, finance, args, config, evaluation)
    return project.build_project_model_with_facts_from_normalized(request)


def build_project_model_package(
    artifact,
    models,
    materialized,
    finance,
    *args,
    config=None,
    evaluation=None,
    stop=None,
    presolve_fixed: bool = False,
    fixed_values_out: dict[str, float] | None = None,
    affine_substitutions_out: list[Any] | None = None,
):
    request = _model_request(artifact, models, materialized, finance, args, config, evaluation)
    return project.build_project_model_package_from_normalized(
        request,
        stop=stop,
        presolve_fixed=presolve_fixed,
        fixed_values_out=fixed_values_out,
        affine_substitutions_out=affine_substitutions_out,
    )


def make_project_builder(artifact, models, materialized, finance, *args, config=None, evaluation=None, stop=None):
    request = _model_request(artifact, models, materialized, finance, args, config, evaluation)
    return project._new_builder_from_normalized(request, stop=stop)


def builder_finance_components(builder: Any) -> dict[str, dict[str, Any]]:
    """Test-only inspection of `_ProjectBuilder` scalar financial component affines."""
    if not builder._economics_prepared:
        builder._prepare_device_economics()
    out: dict[str, dict[str, Any]] = {}
    cur = builder.finance.currency
    for ident in sorted(builder._ident_names()):
        parts = ident.split("__")
        caliber = "upfront" if (len(parts) >= 2 and parts[1] == "construction") else "period"
        affine = builder._ident_affine(ident)
        out[ident] = {
            "unit": cur,
            "caliber": caliber,
            "constant": affine.constant,
            "terms": dict(sorted(affine.terms.items())),
        }
    return out


def finance_component_declarations(artifact, models, materialized, finance, evaluation):
    request = _request(artifact, models, materialized, finance, evaluation)
    builder = project._new_builder_from_normalized(request)
    buses = builder._compute_buses()
    builder._declare_global_symbols()
    bound_instances = builder._bind_technical_scopes()
    builder._collect_semantic_relations(
        buses, bound_instances,
        include_planning=False,
        include_objective=False,
    )
    for inst in sorted(bound_instances):
        builder._expand_instance(inst, bound_instances[inst])
    if builder.analysis.relations("demand"):
        builder._build_monthly_demand()
    if builder.analysis.relations("tiered"):
        builder._build_monthly_tiered()
    builder._build_construction_rows()
    builder._verify_optional_construction_zero_flow()
    builder._prepare_device_economics()
    return builder_finance_components(builder)


def step_series_declarations(artifact, models, materialized, finance, evaluation, **kwargs):
    request = _request(artifact, models, materialized, finance, evaluation)
    return project.step_series_declarations_from_normalized(request)


def generate_highs_bundle(artifact, models, materialized, finance, config, evaluation, *, stop=None):
    request = _request(artifact, models, materialized, finance, evaluation, config)
    bundle = highs_milp.generate_highs_bundle_from_normalized(
        request, parameters=request.get("parameters"), stop=stop,
    )
    return _convert_bundle_to_backend(bundle)


class HighsMilpProvider:
    @property
    def descriptor(self):
        return get_official_generator_descriptor()

    @property
    def ref(self):
        return self.descriptor.ref

    def available(self):
        return True

    generate = staticmethod(generate_highs_bundle)
    generate_with_stop = staticmethod(generate_highs_bundle)


HIGHS_MILP_PROVIDER = HighsMilpProvider()
DESCRIPTOR = get_official_generator_descriptor()


def linear_conversion_for_unit(unit):
    from iesplan.computation.stage_inputs import resolve_unit_spec

    spec = resolve_unit_spec(unit)
    return float(spec["from_si_scale"]), float(spec["from_si_offset"])


def evaluate_forward_finance(
    solution, *, artifact, finance, evaluation, materialized=None, device_models=None, **kwargs,
):
    request = _normalize_inputs(
        artifact, device_models or {}, materialized, finance, evaluation=evaluation, include_planning_compiled=False,
    )
    return evaluate_normalized_finance(solution, request)


def _node(node):
    from iesplan.modeling.contract2 import ast_to_dict

    if node is None or isinstance(
        node, (normalized_input.NumberNode, normalized_input.RefNode,
               normalized_input.UnaryNode, normalized_input.BinaryNode),
    ):
        return node
    return normalized_input.ast_from_dict(ast_to_dict(node))


def _relation(relation):
    if isinstance(relation, normalized_input.MathRelation):
        return relation
    ast = relation.ast
    return normalized_input.MathRelation(
        id=relation.id,
        output=relation.output,
        ast=normalized_input.RelationAst(
            id=ast.id,
            output=ast.output,
            lhs_root=_node(ast.lhs_root),
            rhs_root=_node(ast.rhs_root),
            lhs_refs=tuple(normalized_input.TimeIndexedRef(r.name, r.offset) for r in ast.lhs_refs),
            rhs_refs=tuple(normalized_input.TimeIndexedRef(r.name, r.offset) for r in ast.rhs_refs),
        ),
    )


def lower_expression(node, *args, **kwargs):
    return lower_plugin_expression(_node(node), *args, **kwargs)


def lower_relation(relation, *args, **kwargs):
    return lower_plugin_relation(_relation(relation), *args, **kwargs)


def compile_technical(relation, *args, **kwargs):
    return compile_plugin_technical(_relation(relation), *args, **kwargs)


def monotone_demand_meters(doc, finance, *args, **kwargs):
    if hasattr(finance, "to_dict"):
        finance = normalized_input.build_finance_view(finance.to_dict())
    return normalized_monotone_demand_meters(doc, finance, *args, **kwargs)


def inline_assembly_doc(doc: Mapping[str, Any], device_documents: Mapping[str, Any]) -> dict[str, Any]:
    """Expand synthetic `devices.<id>.definition` nodes into 1.9.0 self-contained nodes."""
    from iesplan.devices import to_assembly_node_dict

    out = dict(doc)
    raw_devices = doc.get("devices") or {}
    inlined: dict[str, Any] = {}
    for inst, node in raw_devices.items():
        if isinstance(node, Mapping) and isinstance(node.get("definition"), Mapping):
            document = device_documents[node["definition"]["id"]]
            converted = to_assembly_node_dict(
                document,
                asset_origin=node.get("asset_origin"),
                predefined_interfaces=node.get("predefined_interfaces") or {},
                economics=node.get("economics"),
            )
            if node.get("properties"):
                converted["properties"] = {
                    **converted["properties"],
                    **{k: dict(v) for k, v in node["properties"].items()},
                }
            for extra in ("names", "extensions", "position"):
                if extra in node and node[extra]:
                    converted[extra] = (
                        dict(node[extra]) if isinstance(node[extra], Mapping) else node[extra]
                    )
            inlined[inst] = converted
        else:
            inlined[inst] = node
    out["devices"] = inlined
    return out



def make_synthetic_builder(*, doc, devices, models, series, finance, evaluation, point_count, step_s):
    """Build a compiler fixture with a deliberately short operating horizon."""
    from iesplan.computation import MaterializedSet
    from iesplan.finance import EvaluationInput, FinanceProfile, merge_effective
    from test_project_model import _finance_payload

    document = {
        "project_baseline": {"resolution": "1h", "start_year": 2026},
        **doc,
        "devices": devices,
    }
    if evaluation is None:
        years = max(1, (point_count + 8759) // 8760)
        evaluation = EvaluationInput(
            evaluation_years=years, construction_period=0, operation_years=years,
            discount_rate=0.0, construction_payments=(),
        )
    if finance is None:
        finance = merge_effective(FinanceProfile.from_dict(_finance_payload()), None)
    materialized = MaterializedSet(operation_years=evaluation.operation_years, series=tuple(series))
    request = _normalize_inputs(document, models, materialized, finance, evaluation=evaluation)
    axis = request["time_axis"]
    axis["point_count"] = point_count
    axis["step_s"] = step_s
    if point_count:
        axis["annual_boundaries"] = [
            [min(start, point_count), min(end, point_count)] for start, end in axis["annual_boundaries"]
        ]
        axis["vat_month_spans"] = [
            [month, start, min(end, point_count)] for month, start, end in axis["vat_month_spans"]
            if start < point_count
        ]
    return project._new_builder_from_normalized(request)


def compile_test_planning_expression(*args, **kwargs):
    from iesplan.core.contracts import compile_planning_expression

    expression = compile_planning_expression(*args, **kwargs)
    return normalized_input.PlanningExpression(expression.aliases, expression.ir, expression.dimension)
