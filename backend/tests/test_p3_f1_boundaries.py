"""F1's public planning/assembly/submit boundaries (1.8.0 device-bound economics)."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import jsonschema
import pytest
from device_testkit import validate_assembly_doc

from iesplan.application.tasks.submissions import (
    InvalidRequestError,
    _check_amount_capabilities,
    _check_amount_evaluation_refs,
)
from iesplan.assembly import (
    ASSEMBLY_SCHEMA_PATH,
    canonicalize_assembly_doc,
    consumed_amounts,
    parse_assembly_doc,
)
from iesplan.assembly.amounts import check_amount_relations, check_amount_sources
from iesplan.core.contracts import Constraint, PlanningConfig, PlanningConfigError
from iesplan.core.yamlmini import dump as yaml_dump
from iesplan.devices import document_from_assembly_node
from iesplan.finance import EffectiveFinanceConfig, EvaluationInput, FinanceTripletError, effective_from_yaml

SAMPLES = Path(__file__).resolve().parents[1] / "iesplan" / "assembly" / "samples"


def _amount(source=None, *, unit="CNY", axis="scalar", coefficient="CNY/kW"):
    return {
        "unit": unit,
        "axis": axis,
        "constant": {"value": "0", "unit": unit},
        "terms": {}
        if source is None
        else {
            "scale": {"coefficient": {"value": "2", "unit": coefficient}, "source": source},
        },
    }


def _device_property(**changes):
    return {
        "kind": "device_property",
        "instance": "pv1",
        "property": "rated_capacity_kwp",
        **changes,
    }


def _constraint(*, period=None, enabled=True):
    return {
        "type": "amount_relation",
        "expression": "spend <= 6 CNY",
        "references": {
            "spend": {"kind": "amount", "id": "spend", "period": period or {"kind": "scalar"}}
        },
        "enabled": enabled,
    }


@pytest.fixture
def context():
    doc = parse_assembly_doc((SAMPLES / "valid/campus.assembly.yaml").read_text()).doc
    finance = effective_from_yaml(
        (SAMPLES / "finance/campus.effective-finance.yaml").read_text()
    ).to_dict()
    finance["amounts"] = {"spend": _amount(_device_property())}
    doc["finance"]["ref"] = {"kind": "object", "object_id": "test-finance"}
    doc["planning"]["constraints"]["spend_limit"] = _constraint()
    return doc, finance, {
        inst: document_from_assembly_node(inst, node)
        for inst, node in doc["devices"].items()
    }


def _validate(doc, finance):
    return validate_assembly_doc(
        deepcopy(doc),
        package_dir=SAMPLES,
        finance_snapshots={"test-finance": EffectiveFinanceConfig.from_dict(finance)},
    )


def test_amount_constraint_roundtrip_deep_freeze_and_schema(context):
    doc, finance, _ = context
    config = PlanningConfig.from_dict(doc["planning"])
    frozen = config.constraints["spend_limit"]
    with pytest.raises(TypeError):
        frozen.references["spend"]["period"]["kind"] = "current"
    assert frozen.to_dict() == _constraint()
    schema = json.loads((SAMPLES.parent / ASSEMBLY_SCHEMA_PATH).read_text())
    jsonschema.validate(doc, schema)
    parsed = parse_assembly_doc(yaml_dump(doc))
    assert parsed.ok, parsed.diagnostics
    result = _validate(doc, finance)
    assert result.artifact, [d.to_dict() for d in result.diagnostics]
    restored = json.loads(result.artifact.canonical_text)
    assert restored["planning"]["constraints"]["spend_limit"] == _constraint()
    assert canonicalize_assembly_doc(restored) == result.artifact.canonical_text


@pytest.mark.parametrize(
    "period",
    [
        {"kind": "current"},
        {"kind": "year_months", "year": "current"},
        {"kind": "financial_year", "year": True},
        {"kind": "financial_year", "year": 0},
        {"kind": "range", "axis": "tax_month", "first": 3, "last": 2},
        {"kind": "scalar", "year": 1},
    ],
)
def test_scalar_constraint_requires_fixed_explicit_period(period):
    with pytest.raises(PlanningConfigError):
        Constraint.from_dict(_constraint(period=period))


@pytest.mark.parametrize(
    ("expression", "reason"),
    [
        ("spend <= 1 kWh", "dimension_mismatch"),
        ("spend * spend <= 6 CNY * 1 CNY", "amount_expression_invalid"),
        ("spend[t] <= 6 CNY", "amount_expression_invalid"),
        ("other <= 6 CNY", "amount_unknown_symbol"),
        ("spend < 6 CNY", "amount_expression_invalid"),
        ("spend <= 6 USD", "dimension_mismatch"),
    ],
)
def test_local_amount_expression_is_affine_and_unit_checked(context, expression, reason):
    doc, finance, _ = context
    doc["planning"]["constraints"]["spend_limit"]["expression"] = expression
    result = _validate(doc, finance)
    assert result.artifact is None
    assert any(d.params.get("reason") == reason for d in result.diagnostics), result.diagnostics


@pytest.mark.parametrize("alias", ["pv_cap", "step_duration", "qconst1", "pv1__construction"])
def test_local_alias_cannot_shadow_public_symbols(context, alias):
    doc, finance, _ = context
    relation = doc["planning"]["constraints"]["spend_limit"]
    relation["references"][alias] = relation["references"].pop("spend")
    relation["expression"] = f"{alias} <= 6 CNY"
    result = _validate(doc, finance)
    assert result.artifact is None
    assert any(d.params.get("reason") == "alias_reserved_collision" for d in result.diagnostics)


def test_device_cost_whole_and_item_references_check_new_instance_and_item_ids(context):
    doc, finance, registry = context
    for target, period in (
        ("construction", {"kind": "scalar"}),
        ("construction.equip", {"kind": "scalar"}),
        ("maintenance", {"kind": "financial_year", "year": 1}),
        ("maintenance.annual_om", {"kind": "financial_year", "year": 1}),
    ):
        finance["amounts"]["spend"] = _amount(
            {
                "kind": "device_cost",
                "instance": "pv1",
                "target": target,
                "basis": "raw",
                "period": period,
            },
            coefficient="1",
        )
        diags = []
        check_amount_sources(doc, EffectiveFinanceConfig.from_dict(finance), registry, diags)
        assert diags == [], diags

    # 不存在的子项 -> amount_device_cost_item_missing
    finance["amounts"]["spend"] = _amount(
        {
            "kind": "device_cost",
            "instance": "pv1",
            "target": "construction.missing_item",
            "basis": "raw",
            "period": {"kind": "scalar"},
        },
        coefficient="1",
    )
    diags = []
    check_amount_sources(doc, EffectiveFinanceConfig.from_dict(finance), registry, diags)
    assert [d.params["reason"] for d in diags] == ["amount_device_cost_item_missing"]

    # existing 设备不允许 device_cost -> amount_device_cost_requires_new_instance
    finance["amounts"]["spend"] = _amount(
        {
            "kind": "device_cost",
            "instance": "grid",
            "target": "construction",
            "basis": "raw",
            "period": {"kind": "scalar"},
        },
        coefficient="1",
    )
    diags = []
    check_amount_sources(doc, EffectiveFinanceConfig.from_dict(finance), registry, diags)
    assert [d.params["reason"] for d in diags] == ["amount_device_cost_requires_new_instance"]


def test_device_property_and_flow_sources_check_instance_property_and_port(context):
    doc, finance, registry = context
    # 未知实例
    finance["amounts"]["spend"] = _amount(_device_property(instance="ghost"))
    diags = []
    check_amount_sources(doc, EffectiveFinanceConfig.from_dict(finance), registry, diags)
    assert [d.params["reason"] for d in diags] == ["amount_unknown_device"]

    # 未知属性
    finance["amounts"]["spend"] = _amount(_device_property(property="ghost_prop"))
    diags = []
    check_amount_sources(doc, EffectiveFinanceConfig.from_dict(finance), registry, diags)
    assert [d.params["reason"] for d in diags] == ["amount_unknown_property"]

    # device_flow 单向非负端口合法
    finance["amounts"]["spend"] = _amount(
        {
            "kind": "device_flow",
            "instance": "pv1",
            "interface": "electric_out",
            "aggregation": "integrate_positive",
            "period": {"kind": "financial_year", "year": 1},
        },
        coefficient="CNY/kWh",
    )
    diags = []
    check_amount_sources(doc, EffectiveFinanceConfig.from_dict(finance), registry, diags)
    assert diags == [], diags

    # device_flow 双向端口拒绝
    finance["amounts"]["spend"] = _amount(
        {
            "kind": "device_flow",
            "instance": "bat1",
            "interface": "electricity",
            "aggregation": "integrate_positive",
            "period": {"kind": "financial_year", "year": 1},
        },
        coefficient="CNY/kWh",
    )
    diags = []
    check_amount_sources(doc, EffectiveFinanceConfig.from_dict(finance), registry, diags)
    assert [d.params["reason"] for d in diags] == ["amount_unknown_or_non_unidirectional_interface"]


def test_device_tariff_checks_existing_device_interface_and_direction_basis(context):
    doc, finance, registry = context
    # purchase 端口不允许 net_revenue
    finance["amounts"]["spend"] = _amount(
        {
            "kind": "device_tariff",
            "instance": "grid",
            "interface": "electricity_import",
            "basis": "net_revenue",
            "period": {"kind": "financial_year", "year": 2},
        },
        coefficient="1",
    )
    diags = []
    check_amount_sources(doc, EffectiveFinanceConfig.from_dict(finance), registry, diags)
    assert [d.params["reason"] for d in diags] == ["amount_tariff_basis_direction_mismatch"]

    # sale 端口不允许 net_basis
    finance["amounts"]["spend"] = _amount(
        {
            "kind": "device_tariff",
            "instance": "grid",
            "interface": "electricity_export",
            "basis": "net_basis",
            "period": {"kind": "financial_year", "year": 2},
        },
        coefficient="1",
    )
    diags = []
    check_amount_sources(doc, EffectiveFinanceConfig.from_dict(finance), registry, diags)
    assert [d.params["reason"] for d in diags] == ["amount_tariff_basis_direction_mismatch"]

    # new 设备不允许 device_tariff
    finance["amounts"]["spend"] = _amount(
        {
            "kind": "device_tariff",
            "instance": "pv1",
            "interface": "electric_out",
            "basis": "raw",
            "period": {"kind": "financial_year", "year": 2},
        },
        coefficient="1",
    )
    diags = []
    check_amount_sources(doc, EffectiveFinanceConfig.from_dict(finance), registry, diags)
    assert [d.params["reason"] for d in diags] == ["amount_device_tariff_requires_existing_instance"]


def test_device_max_capacity_source_requires_declared_max_capacity_charge(context):
    doc, finance, registry = context
    finance["amounts"]["spend"] = _amount(
        {
            "kind": "device_max_capacity",
            "instance": "grid",
            "interface": "electricity_import",
            "basis": "raw",
            "period": {"kind": "tax_month", "month": 1},
        },
        coefficient="1",
    )
    diags = []
    check_amount_sources(doc, EffectiveFinanceConfig.from_dict(finance), registry, diags)
    assert [d.params["reason"] for d in diags] == ["amount_device_max_capacity_missing"]

    doc["devices"]["grid"]["economics"]["energy_tariffs"]["electricity_import"]["max_capacity_charge"] = {
        "rate": {"value": "30", "unit": "CNY/kW"},
        "tax_category": "op_elec",
    }
    diags = []
    check_amount_sources(doc, EffectiveFinanceConfig.from_dict(finance), registry, diags)
    assert diags == []


def test_property_source_period_is_strictly_scalar(context):
    _, finance, _ = context
    finance["amounts"]["spend"]["terms"]["scale"]["source"]["period"] = {
        "kind": "financial_year",
        "year": 2,
    }
    with pytest.raises(FinanceTripletError, match="scalar"):
        EffectiveFinanceConfig.from_dict(finance)


def test_system_quantity_uses_real_variable_unit_and_scope(context):
    doc, finance, registry = context
    doc["system_equations"] = {"plant": {"variables": {"output": {"unit": "kW"}}}}
    finance["amounts"]["spend"] = _amount(
        {
            "kind": "system_quantity",
            "block": "plant",
            "variable": "output",
            "aggregation": "integrate_positive",
            "period": {"kind": "financial_year", "year": 2},
        },
        coefficient="CNY/kWh",
    )
    diagnostics = []
    check_amount_sources(doc, EffectiveFinanceConfig.from_dict(finance), registry, diagnostics)
    assert diagnostics == []
    doc["system_equations"]["plant"]["variables"]["output"]["unit"] = "kg"
    check_amount_sources(doc, EffectiveFinanceConfig.from_dict(finance), registry, diagnostics)
    assert diagnostics[0].params["reason"] == "amount_source_dimension_mismatch"
    source = finance["amounts"]["spend"]["terms"]["scale"]["source"]
    source["variable"] = "not_published"
    diagnostics = []
    check_amount_sources(doc, EffectiveFinanceConfig.from_dict(finance), registry, diagnostics)
    assert diagnostics[0].params["reason"] == "amount_unknown_system_variable"


def test_consumption_closure_does_not_activate_unused_definitions(context):
    doc, finance, _ = context
    finance["amounts"]["idle"] = _amount(_device_property(instance="not_in_project"))
    finance["amounts"]["spend"]["terms"]["scale"] = {
        "coefficient": {"value": "1", "unit": "1"},
        "source": {"kind": "amount", "id": "underlying", "period": {"kind": "scalar"}},
    }
    finance["amounts"]["underlying"] = _amount(_device_property())
    effective = EffectiveFinanceConfig.from_dict(finance)
    assert set(consumed_amounts(doc, effective)) == {"spend", "underlying"}
    doc["planning"]["constraints"]["spend_limit"]["enabled"] = False
    assert consumed_amounts(doc, effective) == ()
    _check_amount_capabilities(
        SimpleNamespace(canonical_text=json.dumps(doc)), effective, "test.generator", ()
    )


def test_active_amount_requires_source_execution_and_same_solution_recovery(context):
    doc, finance, _ = context
    effective = EffectiveFinanceConfig.from_dict(finance)
    artifact = SimpleNamespace(canonical_text=json.dumps(doc))
    with pytest.raises(InvalidRequestError) as error:
        _check_amount_capabilities(artifact, effective, "test.generator", ())
    assert error.value.code == "TASK-REQ-007"
    assert error.value.params["missing_capabilities"] == [
        "finance.amount_constraints",
        "finance.amount_references",
        "finance.financial_facts",
    ]
    _check_amount_capabilities(
        artifact,
        effective,
        "test.generator",
        (
            "finance.amount_constraints",
            "finance.amount_references",
            "finance.financial_facts",
        ),
    )


def test_tax_source_requires_actual_pool_surtax_or_income_capabilities(context):
    from test_finance_s1_triplet_contract import _valid_profile_dict

    from iesplan.finance import FinanceProfile, merge_effective

    doc, _, _ = context
    payload = _valid_profile_dict()
    payload["net_cashflows"] = {}
    payload["amounts"] = {
        "spend": _amount(
            {
                "kind": "tax",
                "source": {"kind": "pool", "id": "main_pool"},
                "measure": "paid",
                "period": {"kind": "tax_month", "month": 1},
            },
            coefficient="1",
        )
    }
    effective = merge_effective(FinanceProfile.from_dict(payload), None)
    artifact = SimpleNamespace(canonical_text=json.dumps(doc))
    capabilities = ("finance.amount_constraints", "finance.amount_references", "finance.financial_facts")
    with pytest.raises(InvalidRequestError) as error:
        _check_amount_capabilities(artifact, effective, "test.generator", capabilities)
    assert error.value.code == "TASK-REQ-007"
    assert error.value.params["missing_capabilities"] == ["finance.credit_pools"]
    assert error.value.params["fields"] == ["effective_finance.amounts.spend.terms.scale.source"]
    _check_amount_capabilities(
        artifact,
        effective,
        "test.generator",
        capabilities + ("finance.credit_pools",),
    )
    doc["planning"]["constraints"]["spend_limit"]["enabled"] = False
    artifact.canonical_text = json.dumps(doc)
    _check_amount_capabilities(artifact, effective, "test.generator", ())


def test_system_and_construction_unit_amount_capabilities_only_when_consumed(context):
    doc, finance, _ = context
    finance["amounts"]["spend"] = _amount(
        {
            "kind": "construction_unit",
            "unit_ref": "u1",
            "period": {"kind": "scalar"},
        },
        coefficient="CNY",
    )
    effective = EffectiveFinanceConfig.from_dict(finance)
    artifact = SimpleNamespace(canonical_text=json.dumps(doc))
    base_caps = ("finance.amount_constraints", "finance.amount_references", "finance.financial_facts")
    with pytest.raises(InvalidRequestError) as error:
        _check_amount_capabilities(artifact, effective, "test.generator", base_caps)
    assert error.value.params["missing_capabilities"] == ["planning.construction_activation"]
    _check_amount_capabilities(
        artifact, effective, "test.generator", base_caps + ("planning.construction_activation",)
    )


def test_fixed_periods_checked_once_with_actual_evaluation(context):
    doc, finance, _ = context
    finance["amounts"]["spend"] = _amount(
        {
            "kind": "device_tariff",
            "instance": "grid",
            "interface": "electricity_import",
            "basis": "raw",
            "period": {"kind": "financial_year", "year": 4},
        },
        coefficient="1",
    )
    effective = EffectiveFinanceConfig.from_dict(finance)
    artifact = SimpleNamespace(canonical_text=json.dumps(doc))
    evaluation = EvaluationInput(
        evaluation_years=3,
        construction_period=1,
        operation_years=2,
        discount_rate=0.08,
        construction_payments=(),
    )
    with pytest.raises(InvalidRequestError) as error:
        _check_amount_evaluation_refs(evaluation, artifact, effective)
    assert error.value.code == "TASK-REQ-015"
    assert error.value.params["limit"] == 3
    assert error.value.location["field"] == "effective_finance.amounts.spend.terms.scale.source.period"

    finance["amounts"]["spend"] = _amount(axis="financial_year")
    effective = EffectiveFinanceConfig.from_dict(finance)
    doc["planning"]["constraints"]["spend_limit"]["references"]["spend"]["period"] = {
        "kind": "financial_year",
        "year": 4,
    }
    artifact.canonical_text = json.dumps(doc)
    with pytest.raises(InvalidRequestError) as error:
        _check_amount_evaluation_refs(evaluation, artifact, effective)
    assert error.value.params["limit"] == 3
    assert error.value.location["field"] == "planning.constraints.spend_limit.references.spend.period"


def test_net_cashflow_amount_reference_is_a_consumption_root(context):
    doc, finance, _ = context
    doc["planning"]["constraints"]["spend_limit"]["enabled"] = False
    finance["net_cashflows"]["recovery"] = {
        "at": {"kind": "evaluation_end"},
        "direction": "inflow",
        "amount": {"kind": "amount_ref", "id": "spend"},
    }
    effective = EffectiveFinanceConfig.from_dict(finance)
    assert consumed_amounts(doc, effective) == ("spend",)


def test_baseline_reference_requires_frozen_baseline_capability(context):
    doc, finance, _ = context
    doc["planning"]["constraints"]["spend_limit"]["references"]["spend"]["kind"] = "baseline"
    artifact = SimpleNamespace(canonical_text=json.dumps(doc))
    with pytest.raises(InvalidRequestError) as error:
        _check_amount_capabilities(
            artifact,
            EffectiveFinanceConfig.from_dict(finance),
            "test.generator",
            (
                "finance.amount_constraints",
                "finance.amount_references",
                "finance.financial_facts",
            ),
        )
    assert error.value.params["missing_capabilities"] == ["finance.frozen_baseline"]
    assert error.value.params["fields"] == ["planning.constraints.spend_limit.references.spend"]


def test_planning_save_uses_effective_amount_units_without_full_topology(context):
    doc, finance, _ = context
    plan = deepcopy(doc["planning"])
    diags = []
    check_amount_relations(plan, EffectiveFinanceConfig.from_dict(finance), diags)
    assert diags == []
    plan["constraints"]["spend_limit"]["references"]["spend"]["period"] = {
        "kind": "financial_year",
        "year": 2,
    }
    check_amount_relations(plan, EffectiveFinanceConfig.from_dict(finance), diags)
    assert diags[0].params["reason"] == "amount_period_axis_mismatch"
    assert diags[0].location["field"].endswith("references.spend.period")


def test_planning_revision_persists_amount_references_and_rejects_bad_units(context, tmp_path, monkeypatch):
    from auth_helpers import make_user
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from iesplan.application.configuration import revisions
    from iesplan.application.projects import lifecycle
    from iesplan.config import settings
    from iesplan.db import Base
    from iesplan.identity.persistence import User  # noqa: F401
    from iesplan.tasks.persistence import Task  # noqa: F401

    doc, finance, _ = context
    profile_payload = {
        "schema": "ies.finance-profile",
        "schema_version": "1.0.0",
        "profile": {
            "id": "amount-save",
            "region": "test",
            "currency": "CNY",
            "base_year": 2026,
            "price_basis": "tax_inclusive",
        },
        **{
            key: deepcopy(finance[key])
            for key in (
                "credit_pools",
                "tax_categories",
                "surtaxes",
                "income_tax",
                "net_cashflows",
            )
        },
    }
    overrides_payload = {
        "schema": "ies.finance-overrides",
        "schema_version": "1.0.0",
        "profile_ref": {"id": "amount-save"},
        "amounts": deepcopy(finance["amounts"]),
    }
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    engine = create_engine("sqlite+pysqlite://")
    Base.metadata.create_all(engine)
    try:
        with Session(engine, expire_on_commit=False) as session:
            owner = make_user(session, "amount_save_owner")
            project = lifecycle.create_project(
                session,
                owner,
                "Amount input",
                baseline_resolution="1h",
                baseline_start_year=2026, baseline_operation_years=1,
                baseline_scenario_mode="single",
            )
            revisions.register_finance_profile(session, profile_payload, owner.id)
            revisions.set_project_finance_profile(session, project.id, "amount-save", owner.id)
            revisions.save_finance_overrides(session, project.id, overrides_payload, owner.id)
            _, revision = revisions.save_planning_config(session, project.id, doc["planning"], owner.id)
            restored, read_revision, _ = revisions.get_planning_config(session, project.id)
            assert read_revision == revision
            assert restored.constraints["spend_limit"].to_dict() == _constraint()
            bad = deepcopy(doc["planning"])
            bad["constraints"]["spend_limit"]["expression"] = "spend <= 1 kWh"
            with pytest.raises(revisions.InvalidRequestError) as error:
                revisions.save_planning_config(session, project.id, bad, owner.id)
            assert error.value.code == "PROJ-PLAN-003"
            assert error.value.params["diagnostics"][0]["field"].endswith("spend_limit.expression")
            restored, current, _ = revisions.get_planning_config(session, project.id)
            assert current == revision
            assert restored.constraints["spend_limit"].expression == "spend <= 6 CNY"
    finally:
        engine.dispose()
