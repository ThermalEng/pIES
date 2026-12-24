"""ISSUE-06 S1 (1.8.0): 退役 evaluation.maintenance_expenses 拒收 + 设备内聚 maintenance[] 契约。"""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path

import pytest
from auth_helpers import make_user
from device_testkit import validate_assembly_doc
from test_task_config_revision import (
    _clean_state as _clean_state,
)
from test_task_config_revision import (
    _h,
    _prepare_project,
    _save_config,
)
from test_task_config_revision import (
    client as client,
)
from test_task_config_revision import (
    db as db,
)
from test_task_config_revision import (
    engine as engine,
)
from test_task_config_revision import (
    factory as factory,
)

from iesplan.application.tasks.submissions import _evaluation_identity
from iesplan.assembly.rules.planning import finance_identifiers
from iesplan.core.yamlmini import load as yaml_load
from iesplan.finance import ConstructionPayment, EffectiveFinanceConfig, EvaluationInput
from iesplan.tasks.contracts import InvalidRequestError, parse_evaluation_input

SAMPLES_DIR = Path(__file__).resolve().parent.parent / "iesplan" / "assembly" / "samples"


def _eval_input(**overrides) -> dict:
    base = {
        "evaluation_years": 2,
        "construction_period": 0,
        "operation_years": 2,
        "discount_rate": 0.08,
        "construction_payments": [{"t": 0, "ratio": 1}],
    }
    base.update(overrides)
    return base


def _campus_doc_and_finance():
    doc = yaml_load((SAMPLES_DIR / "valid" / "campus.assembly.yaml").read_text("utf-8"))
    fin_doc = yaml_load((SAMPLES_DIR / "finance" / "campus.effective-finance.yaml").read_text("utf-8"))
    doc["project_baseline"]["operation_years"] = 10  # Maintenance schedules include year 10.
    # Sample CSVs cover 1 year (8760h); use constants for 10y maintenance tests.
    doc["devices"]["elec_load"]["predefined_interfaces"]["electricity_demand"] = {
        "mode": "constant",
        "value": 100,
    }
    doc["devices"]["heat_load"]["predefined_interfaces"]["heat_demand"] = {
        "mode": "constant",
        "value": 150,
    }
    doc["devices"]["pv1"]["predefined_interfaces"]["solar_irradiance"] = {
        "mode": "constant",
        "value": 500,
    }
    doc["finance"]["ref"] = {"kind": "object", "object_id": "fin:campus"}
    return doc, EffectiveFinanceConfig.from_dict(fin_doc)


def _validate(doc, effective):
    return validate_assembly_doc(
        deepcopy(doc),
        package_dir=SAMPLES_DIR,
        finance_snapshots={"fin:campus": effective},
    )


@pytest.mark.parametrize(
    "expenses",
    [
        [],
        [{"year": 2, "amount": "100", "currency": "CNY"}],
    ],
    ids=["empty-list", "nonempty-list"],
)
def test_retired_evaluation_maintenance_expenses_rejected_with_015(expenses) -> None:
    """1.8.0 退役 evaluation.maintenance_expenses：无论空列表或非空一律 400 TASK-REQ-015。"""
    with pytest.raises(InvalidRequestError) as raised:
        parse_evaluation_input(_eval_input(maintenance_expenses=expenses))
    assert raised.value.code == "TASK-REQ-015"
    assert (raised.value.location or {}).get("field") == "evaluation"
    assert "maintenance_expenses" in raised.value.params.get("unknown", [])


def test_five_field_evaluation_frozen_roundtrip_and_identity() -> None:
    parsed = parse_evaluation_input(
        _eval_input(
            evaluation_years=3,
            construction_period=1,
            operation_years=2,
            construction_payments=[{"t": 0, "ratio": 0.6}, {"t": 1, "ratio": 0.4}],
        )
    )
    assert parsed == EvaluationInput(
        evaluation_years=3,
        construction_period=1,
        operation_years=2,
        discount_rate=0.08,
        construction_payments=(
            ConstructionPayment(t=0, ratio="0.6"),
            ConstructionPayment(t=1, ratio="0.4"),
        ),
    )
    frozen = {
        "evaluation_years": parsed.evaluation_years,
        "construction_period": parsed.construction_period,
        "operation_years": parsed.operation_years,
        "discount_rate": parsed.discount_rate,
        "construction_payments": [
            {"t": p.t, "ratio": p.ratio} for p in parsed.construction_payments
        ],
    }
    assert EvaluationInput.from_frozen(frozen) == parsed
    original = {**frozen, "confirmed_by": 7, "confirmed_at": "first"}
    assert _evaluation_identity(original) == _evaluation_identity({**original, "confirmed_at": "second"})
    changed_pay = {**original, "construction_payments": [{"t": 0, "ratio": "0.5"}, {"t": 1, "ratio": "0.5"}]}
    assert _evaluation_identity(original) != _evaluation_identity(changed_pay)


def test_device_bound_maintenance_three_kinds_and_planning_identifiers() -> None:
    """1.8.0 设备内聚 maintenance[] 三种形态混合相加与规划标识符投影。"""
    doc, eff = _campus_doc_and_finance()
    doc["devices"]["bat1"]["economics"]["maintenance"] = [
        {
            "id": "fixed_annual",
            "kind": "annual_constant",
            "tax_category": "op_maint",
            "unit_cost": {"value": "5000", "unit": "CNY/a"},
        },
        {
            "id": "scale_annual",
            "kind": "annual_constant",
            "tax_category": "op_maint",
            "property": "capacity_kwh",
            "unit_cost": {"value": "18", "unit": "CNY/kWh/a"},
        },
        {
            "id": "cell_swap",
            "kind": "annual_series",
            "tax_category": "cap_equip",
            "property": "capacity_kwh",
            "schedule": {
                "5": {"value": "400", "unit": "CNY/kWh"},
                "10": {"value": "350", "unit": "CNY/kWh"},
            },
        },
        {
            "id": "fixed_overhaul",
            "kind": "annual_series",
            "tax_category": "op_maint",
            "schedule": {"3": {"value": "12000", "unit": "CNY"}},
        },
    ]
    doc["devices"]["pv1"]["economics"]["maintenance"] = [
        {
            "id": "flow_om",
            "kind": "interface_flow",
            "tax_category": "op_maint",
            "interface": "electric_out",
            "aggregation": "integrate_positive",
            "unit_cost": {"value": "0.01", "unit": "CNY/kWh"},
        },
    ]
    doc["planning"]["objective"]["expression"] = (
        "bat1__maintenance + bat1__maintenance__cell_swap + pv1__maintenance__flow_om"
    )
    result = _validate(doc, eff)
    assert result.artifact is not None, [d.to_dict() for d in result.diagnostics]

    dims, _ = finance_identifiers(doc, eff)
    for ident in (
        "bat1__maintenance",
        "bat1__maintenance__fixed_annual",
        "bat1__maintenance__scale_annual",
        "bat1__maintenance__cell_swap",
        "bat1__maintenance__fixed_overhaul",
        "pv1__maintenance",
        "pv1__maintenance__flow_om",
    ):
        assert dims[ident]["currency"] == 1


@pytest.mark.parametrize(
    "item, expected_reason",
    [
        (
            {
                "id": "bad_cat",
                "kind": "annual_constant",
                "tax_category": "cap_equip",
                "property": "rated_capacity_kwp",
                "unit_cost": {"value": "35", "unit": "CNY/kW/a"},
            },
            "maintenance_kind_requires_operating_category",
        ),
        (
            {
                "id": "bad_unit",
                "kind": "annual_constant",
                "tax_category": "op_maint",
                "unit_cost": {"value": "500", "unit": "CNY"},
            },
            "currency_mismatch",
        ),
        (
            {
                "id": "bad_dim",
                "kind": "annual_constant",
                "tax_category": "op_maint",
                "property": "rated_capacity_kwp",
                "unit_cost": {"value": "35", "unit": "CNY/kWh/a"},
            },
            "annual_constant_dimension_mismatch",
        ),
        (
            {
                "id": "bad_series_dim",
                "kind": "annual_series",
                "tax_category": "cap_equip",
                "property": "rated_capacity_kwp",
                "schedule": {"5": {"value": "100", "unit": "CNY/kWh"}},
            },
            "annual_series_dimension_mismatch",
        ),
        (
            {
                "id": "bad_flow_dim",
                "kind": "interface_flow",
                "tax_category": "op_maint",
                "interface": "electric_out",
                "aggregation": "integrate_positive",
                "unit_cost": {"value": "0.01", "unit": "CNY/kW"},
            },
            "interface_flow_dimension_mismatch",
        ),
        (
            {
                "id": "bad_flow_cat",
                "kind": "interface_flow",
                "tax_category": "cap_equip",
                "interface": "electric_out",
                "aggregation": "integrate_positive",
                "unit_cost": {"value": "0.01", "unit": "CNY/kWh"},
            },
            "maintenance_kind_requires_operating_category",
        ),
    ],
)
def test_device_maintenance_domain_errors_blocked(item, expected_reason) -> None:
    doc, eff = _campus_doc_and_finance()
    doc["devices"]["pv1"]["economics"]["maintenance"] = [item]
    result = _validate(doc, eff)
    assert result.artifact is None
    assert any(
        d.code == "ASM-BIND-002" and d.params.get("reason") == expected_reason
        for d in result.diagnostics
    ), [d.to_dict() for d in result.diagnostics]


def test_maintenance_duplicate_id_and_existing_device_forbids_maintenance() -> None:
    doc, eff = _campus_doc_and_finance()
    doc["devices"]["pv1"]["economics"]["maintenance"].append(
        deepcopy(doc["devices"]["pv1"]["economics"]["maintenance"][0])
    )
    res_dup = _validate(doc, eff)
    assert res_dup.artifact is None
    assert any(d.params.get("reason") == "duplicate_maintenance_item_id" for d in res_dup.diagnostics)

    doc2, eff2 = _campus_doc_and_finance()
    doc2["devices"]["grid"]["economics"]["maintenance"] = [
        {
            "id": "om1",
            "kind": "annual_constant",
            "tax_category": "op_maint",
            "unit_cost": {"value": "100", "unit": "CNY/a"},
        }
    ]
    res_existing = _validate(doc2, eff2)
    assert res_existing.artifact is None
    assert any(d.blocking for d in res_existing.diagnostics)


def test_public_submit_accepts_five_field_eval_and_rejects_retired_maintenance(client, db) -> None:
    owner = make_user(db, "owner_issue06_gate")
    pid = _prepare_project(client, db, owner, operation_years=2)
    rev = _save_config(client, pid, owner)

    def submit(evaluation, key):
        return client.post(
            f"/api/projects/{pid}/tasks",
            json={
                "task_type": "calc",
                "config": {"config_revision": rev},
                "idempotency_key": key,
                "evaluation": evaluation,
            },
            headers=_h(client, owner),
        )

    ok = submit(_eval_input(), "s1-180-ok")
    assert ok.status_code == 201, ok.text

    retired = submit(_eval_input(maintenance_expenses=[]), "s1-180-retired")
    assert retired.status_code == 400, retired.text
    assert retired.json()["error"]["code"] == "TASK-REQ-015"
