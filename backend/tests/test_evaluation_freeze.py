"""评价确认提交闸门 + 快照冻结 + 运营期覆盖核对（1.8.0 契约）。

- 提交边界类型化解析(``parse_evaluation_input``): 顶层 ``evaluation`` 块
  必填五字段(``evaluation_years``、``construction_period``、``operation_years``、
  ``discount_rate``、``construction_payments``) + 可选 ``comparison``；
  旧 ``maintenance_expenses`` 已退役(一律 400 TASK-REQ-015 拒收)；
- 快照冻结: 顶层 ``evaluation`` 块含时轴/折现率/付款/确认人/确认时间，不进
  ``calc_config`` 正文与 ``task_params``；
- 运营期覆盖(``check_tariff_horizon_coverage``): 按 1.8.0 设备内聚
  ``devices.<id>.economics.energy_tariffs.<iface>.pricing`` 核对 ``data_full``/``data_repeat``。
"""

from __future__ import annotations

import pytest
from test_task_config_revision import (
    _clean_state as _clean_state,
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

from iesplan import tasks as tasks_domain
from iesplan.finance import (
    ConstructionPayment,
    EvaluationInput,
)
from iesplan.tasks.contracts import (
    InvalidRequestError,
    check_tariff_horizon_coverage,
    parse_evaluation_input,
)


def _eval(**overrides):
    """合法评价输入基线(K=1、N=2、E=3，付款 0.6/0.4)。"""
    base = {
        "evaluation_years": 3,
        "construction_period": 1,
        "operation_years": 2,
        "discount_rate": 0.08,
        "construction_payments": [{"t": 0, "ratio": 0.6}, {"t": 1, "ratio": 0.4}],
    }
    base.update(overrides)
    return base


# ---------------------------------------------------------------------------
# 提交边界类型化解析
# ---------------------------------------------------------------------------


def test_evaluation_missing_and_retired_keys_blocked_015() -> None:
    """缺失形态、未知键及已退役 maintenance_expenses 一律 400 TASK-REQ-015。"""
    for raw in (
        None,
        {},
        {"evaluation_years": 3},
        {"discount_rate": 0.08},
        dict(_eval(), extra=1),
        dict(_eval(), maintenance_expenses=[]),
        dict(_eval(), maintenance_expenses=[{"year": 3, "amount": "1000", "currency": "CNY"}]),
    ):
        with pytest.raises(InvalidRequestError) as exc_info:
            parse_evaluation_input(raw)
        assert exc_info.value.code == "TASK-REQ-015", raw


@pytest.mark.parametrize("years", [0, -1, True, "3", 1.0, None])
def test_evaluation_bad_years_points_at_years_field(years) -> None:
    with pytest.raises(InvalidRequestError) as exc_info:
        parse_evaluation_input(_eval(evaluation_years=years))
    assert exc_info.value.code == "TASK-REQ-015"
    assert (exc_info.value.location or {}).get("field") == "evaluation.evaluation_years"


@pytest.mark.parametrize("rate", [-0.01, 1.01, 2, float("inf"), float("nan"), True, "0.08", None])
def test_evaluation_bad_discount_rate_points_at_rate_field(rate) -> None:
    with pytest.raises(InvalidRequestError) as exc_info:
        parse_evaluation_input(_eval(discount_rate=rate))
    assert exc_info.value.code == "TASK-REQ-015"
    assert (exc_info.value.location or {}).get("field") == "evaluation.discount_rate"


def test_evaluation_multi_year_accepted_as_continuous_horizon() -> None:
    for years in (1, 2, 3, 25):
        parsed = parse_evaluation_input(
            _eval(
                evaluation_years=years,
                construction_period=0,
                operation_years=years,
                construction_payments=[{"t": 0, "ratio": 1}],
            )
        )
        assert parsed == EvaluationInput(
            evaluation_years=years,
            construction_period=0,
            operation_years=years,
            discount_rate=0.08,
            construction_payments=(ConstructionPayment(t=0, ratio="1"),),
        )


def test_evaluation_single_year_parses() -> None:
    assert parse_evaluation_input(
        _eval(
            evaluation_years=1,
            construction_period=0,
            operation_years=1,
            construction_payments=[{"t": 0, "ratio": 1}],
        )
    ) == EvaluationInput(
        evaluation_years=1,
        construction_period=0,
        operation_years=1,
        discount_rate=0.08,
        construction_payments=(ConstructionPayment(t=0, ratio="1"),),
    )
    assert parse_evaluation_input(_eval(discount_rate=0)).discount_rate == 0.0
    assert parse_evaluation_input(_eval(discount_rate=1)).discount_rate == 1.0


def test_evaluation_explicit_zero_construction_period() -> None:
    parsed = parse_evaluation_input(
        _eval(
            evaluation_years=2,
            construction_period=0,
            operation_years=2,
            construction_payments=[{"t": 0, "ratio": 1}],
        )
    )
    assert (parsed.evaluation_years, parsed.construction_period) == (2, 0)


@pytest.mark.parametrize("period", [-1, True, 1.0, "1", None])
def test_evaluation_bad_construction_period_blocked_015(period) -> None:
    with pytest.raises(InvalidRequestError) as exc_info:
        parse_evaluation_input(_eval(construction_period=period))
    assert exc_info.value.code == "TASK-REQ-015"


@pytest.mark.parametrize("operation", [0, -1, True, "2"])
def test_evaluation_bad_operation_years_blocked_015(operation) -> None:
    with pytest.raises(InvalidRequestError) as exc_info:
        parse_evaluation_input(_eval(evaluation_years=3, operation_years=operation))
    assert exc_info.value.code == "TASK-REQ-015"


@pytest.mark.parametrize(
    "years,period,operation", [(2, 1, 2), (4, 1, 2), (3, 0, 2), (3, 2, 2)]
)
def test_evaluation_relation_mismatch_blocked_015(years, period, operation) -> None:
    with pytest.raises(InvalidRequestError) as exc_info:
        parse_evaluation_input(
            _eval(
                evaluation_years=years,
                construction_period=period,
                operation_years=operation,
            )
        )
    assert exc_info.value.code == "TASK-REQ-015"


def test_evaluation_missing_required_key_blocked_015() -> None:
    raw = _eval()
    del raw["construction_payments"]
    with pytest.raises(InvalidRequestError) as exc_info:
        parse_evaluation_input(raw)
    assert exc_info.value.code == "TASK-REQ-015"


@pytest.mark.parametrize(
    "payments",
    [
        "x",
        [{"t": 0}],
        [{"ratio": 0.6}],
        [{"t": 0, "ratio": 0.6, "extra": 1}],
        [{"t": -1, "ratio": 1}],
        [{"t": 2, "ratio": 1}],
        [{"t": True, "ratio": 1}],
        [{"t": 0, "ratio": -0.1}],
        [{"t": 0, "ratio": 1.1}],
        [{"t": 0, "ratio": True}],
        [{"t": 0, "ratio": "0.6"}],
        [{"t": 0, "ratio": 0.6}, {"t": 1, "ratio": 0.3}],
        [{"t": 0, "ratio": 0.6}, {"t": 1, "ratio": 0.5}],
        [],
    ],
)
def test_evaluation_bad_construction_payments_blocked_015(payments) -> None:
    with pytest.raises(InvalidRequestError) as exc_info:
        parse_evaluation_input(_eval(construction_payments=payments))
    assert exc_info.value.code == "TASK-REQ-015"


def test_evaluation_decimal_ratio_sum_exactly_one() -> None:
    parsed = parse_evaluation_input(_eval())
    assert parsed.construction_payments == (
        ConstructionPayment(t=0, ratio="0.6"),
        ConstructionPayment(t=1, ratio="0.4"),
    )


def test_evaluation_zero_construction_single_payment() -> None:
    parsed = parse_evaluation_input(
        _eval(
            evaluation_years=2,
            construction_period=0,
            operation_years=2,
            construction_payments=[{"t": 0, "ratio": 1}],
        )
    )
    assert parsed.construction_payments == (ConstructionPayment(t=0, ratio="1"),)


# ---------------------------------------------------------------------------
# 运营期覆盖核对（1.8.0 设备内聚计价）
# ---------------------------------------------------------------------------


def _devices_with_pricing(pricing: dict) -> dict:
    return {
        "grid": {
            "asset_origin": "existing",
            "economics": {
                "energy_tariffs": {
                    "electricity_import": {
                        "direction": "purchase",
                        "tax_category": "op_elec",
                        "pricing": pricing,
                    }
                }
            },
        }
    }


def test_horizon_coverage_passes_for_matching_series() -> None:
    check_tariff_horizon_coverage(
        baseline_resolution="1h",
        baseline_start_year=2024,
        operation_years=1,
        devices=_devices_with_pricing(
            {
                "kind": "time_series",
                "mode": "data_full",
                "ref": "a" * 64,
                "series_meta": {"resolution": "1h", "point_count": 8784, "unit": "CNY/kWh"},
            }
        ),
    )


def test_horizon_coverage_multi_year_scales_with_calendar() -> None:
    check_tariff_horizon_coverage(
        baseline_resolution="1h",
        baseline_start_year=2024,
        operation_years=2,
        devices=_devices_with_pricing(
            {
                "kind": "time_series",
                "mode": "data_full",
                "ref": "a" * 64,
                "series_meta": {"resolution": "1h", "point_count": 8784 + 8760, "unit": "CNY/kWh"},
            }
        ),
    )


def test_horizon_coverage_blocks_mismatch_017() -> None:
    with pytest.raises(InvalidRequestError) as exc_info:
        check_tariff_horizon_coverage(
            baseline_resolution="1h",
            baseline_start_year=2024,
            operation_years=1,
            devices=_devices_with_pricing(
                {
                    "kind": "time_series",
                    "mode": "data_full",
                    "ref": "a" * 64,
                    "series_meta": {"resolution": "1h", "point_count": 8760, "unit": "CNY/kWh"},
                }
            ),
        )
    assert exc_info.value.code == "TASK-REQ-017"
    assert exc_info.value.params["expected_point_count"] == 8784


def test_horizon_coverage_constant_and_data_repeat() -> None:
    check_tariff_horizon_coverage(
        baseline_resolution="1h",
        baseline_start_year=2026,
        operation_years=1,
        devices=_devices_with_pricing(
            {"kind": "constant", "value": {"value": "0.7", "unit": "CNY/kWh"}}
        ),
    )
    check_tariff_horizon_coverage(
        baseline_resolution="1h",
        baseline_start_year=2026,
        operation_years=2,
        devices=_devices_with_pricing(
            {
                "kind": "time_series",
                "mode": "data_repeat",
                "ref": "a" * 64,
                "series_meta": {"resolution": "1h", "point_count": 24, "unit": "CNY/kWh"},
            }
        ),
    )
    with pytest.raises(InvalidRequestError) as exc_info:
        check_tariff_horizon_coverage(
            baseline_resolution="1h",
            baseline_start_year=2026,
            operation_years=1,
            devices=_devices_with_pricing(
                {
                    "kind": "time_series",
                    "mode": "data_repeat",
                    "ref": "a" * 64,
                    "series_meta": {"resolution": "1h", "point_count": 0, "unit": "CNY/kWh"},
                }
            ),
        )
    assert exc_info.value.code == "TASK-REQ-017"


# ---------------------------------------------------------------------------
# API: 闸门 + 快照冻结 + 复用身份
# ---------------------------------------------------------------------------


def _post(client, pid, user, config, key, evaluation="default"):  # noqa: F811
    from test_task_config_revision import _h  # noqa: E402

    body: dict = {"task_type": "calc", "config": config, "idempotency_key": key}
    if evaluation == "default":
        evaluation = {
            "evaluation_years": 1,
            "construction_period": 0,
            "operation_years": 1,
            "discount_rate": 0.08,
            "construction_payments": [{"t": 0, "ratio": 1}],
        }
    if evaluation is not None:
        body["evaluation"] = evaluation
    return client.post(
        f"/api/projects/{pid}/tasks",
        json=body,
        headers=_h(client, user),
    )


def test_submit_without_evaluation_400_015(client, db) -> None:  # noqa: F811
    from auth_helpers import make_user
    from test_task_config_revision import _prepare_project, _save_config

    owner = make_user(db, "owner_eval_015")
    pid = _prepare_project(client, db, owner, name="评价门禁015项目")
    rev = _save_config(client, pid, owner)
    resp = _post(client, pid, owner, {"config_revision": rev}, "eval-015", evaluation=None)
    assert resp.status_code == 400, resp.text
    assert resp.json()["error"]["code"] == "TASK-REQ-015"


def test_submit_evaluation_in_config_ignored_015(client, db) -> None:  # noqa: F811
    from auth_helpers import make_user
    from test_task_config_revision import _prepare_project, _save_config

    owner = make_user(db, "owner_eval_cfg")
    pid = _prepare_project(client, db, owner, name="评价顶层项目")
    rev = _save_config(client, pid, owner)
    resp = _post(
        client,
        pid,
        owner,
        {
            "config_revision": rev,
            "evaluation": {"evaluation_years": 1, "discount_rate": 0.08},
        },
        "eval-cfg-1",
        evaluation=None,
    )
    assert resp.status_code == 400, resp.text
    assert resp.json()["error"]["code"] == "TASK-REQ-001"


def _k1n2(rate=0.08):
    return {
        "evaluation_years": 3,
        "construction_period": 1,
        "operation_years": 2,
        "discount_rate": rate,
        "construction_payments": [{"t": 0, "ratio": 0.6}, {"t": 1, "ratio": 0.4}],
    }


def test_snapshot_freezes_evaluation_and_identity(  # noqa: F811
    client, db, factory
) -> None:
    from auth_helpers import make_user
    from test_task_config_revision import _prepare_project, _save_config

    from iesplan.core.jsonutil import jsonable

    owner = make_user(db, "owner_eval_snap")
    pid = _prepare_project(client, db, owner, name="评价快照项目", operation_years=2)
    rev = _save_config(client, pid, owner)

    def _submit_eval(payload, key):
        resp = _post(
            client,
            pid,
            owner,
            {"config_revision": rev},
            key,
            evaluation=payload,
        )
        assert resp.status_code == 201, resp.text
        return resp.json()["task"]

    first = _submit_eval(_k1n2(), "eval-snap-1")
    snap = tasks_domain.get_snapshot(factory(), first["calc_snapshot_id"])
    assert snap is not None
    assert snap.schema_version == "1.0.0"
    frozen = jsonable(dict(snap.calc_config_snapshot))
    assert "evaluation" not in frozen
    assert "evaluation" not in frozen.get("task_params", {})
    evaluation = jsonable(dict(snap.evaluation))
    assert evaluation["evaluation_years"] == 3
    assert evaluation["construction_period"] == 1
    assert evaluation["operation_years"] == 2
    assert evaluation["discount_rate"] == 0.08
    assert evaluation["construction_payments"] == [
        {"t": 0, "ratio": "0.6"},
        {"t": 1, "ratio": "0.4"},
    ]
    assert "maintenance_expenses" not in evaluation
    assert evaluation["confirmed_by"] == owner.id
    assert evaluation["confirmed_at"]

    # 同输入复用快照
    replay = _submit_eval(_k1n2(), "eval-snap-2")
    assert replay["calc_snapshot_id"] == first["calc_snapshot_id"]
    # 省略 evaluation.operation_years 时由项目固定基线推导，且与显式同值复用同一快照
    omitted_op = _k1n2()
    omitted_op.pop("operation_years")
    derived = _submit_eval(omitted_op, "eval-snap-omitted-op")
    assert derived["calc_snapshot_id"] == first["calc_snapshot_id"]
    # 显式传入与项目基线不符的 operation_years 仍被拒绝
    bad_op = _k1n2()
    bad_op["operation_years"] = 3
    bad_op["evaluation_years"] = 4
    bad_resp = _post(
        client,
        pid,
        owner,
        {"config_revision": rev},
        "eval-snap-bad-op",
        evaluation=bad_op,
    )
    assert bad_resp.status_code == 400
    # 折现率不同 → 新快照
    other = _submit_eval(_k1n2(rate=0.05), "eval-snap-3")
    assert other["calc_snapshot_id"] != first["calc_snapshot_id"]
    # 付款不同 → 新快照
    other_pay = _k1n2()
    other_pay["construction_payments"] = [{"t": 0, "ratio": 0.5}, {"t": 1, "ratio": 0.5}]
    branched = _submit_eval(other_pay, "eval-snap-4")
    assert branched["calc_snapshot_id"] != first["calc_snapshot_id"]

    # 多年无建设期提交直达快照冻结
    resp = _post(
        client,
        pid,
        owner,
        {"config_revision": rev},
        "eval-snap-multi",
        evaluation={
            "evaluation_years": 2,
            "construction_period": 0,
            "operation_years": 2,
            "discount_rate": 0.08,
            "construction_payments": [{"t": 0, "ratio": 1}],
        },
    )
    assert resp.status_code == 201, resp.text
    multi = resp.json()["task"]
    multi_snap = tasks_domain.get_snapshot(factory(), multi["calc_snapshot_id"])
    assert multi_snap is not None
    multi_config = jsonable(dict(multi_snap.calc_config_snapshot))
    assert "evaluation" not in multi_config
    multi_eval = jsonable(dict(multi_snap.evaluation))
    assert multi_eval["evaluation_years"] == 2
    assert multi_eval["construction_period"] == 0
    assert multi_eval["operation_years"] == 2
    assert multi_eval["discount_rate"] == 0.08
    assert multi_eval["confirmed_by"] == owner.id
    assert multi_eval["confirmed_at"]


def test_submit_retired_maintenance_expenses_blocked_015(  # noqa: F811
    client, db,
) -> None:
    from auth_helpers import make_user
    from test_task_config_revision import _prepare_project, _save_config

    owner = make_user(db, "owner_eval_retired")
    pid = _prepare_project(client, db, owner, name="退役维护清单项目", operation_years=2)
    rev = _save_config(client, pid, owner)
    payload = _k1n2()
    payload["maintenance_expenses"] = [{"year": 3, "amount": "1000.00", "currency": "CNY"}]
    resp = _post(client, pid, owner, {"config_revision": rev}, "eval-retired-1", evaluation=payload)
    assert resp.status_code == 400, resp.text
    assert resp.json()["error"]["code"] == "TASK-REQ-015"


def test_snapshot_reuse_identity_includes_confirmer() -> None:
    from iesplan.application.tasks.submissions import _evaluation_identity

    base = {
        "evaluation_years": 3,
        "construction_period": 1,
        "operation_years": 2,
        "discount_rate": 0.08,
        "construction_payments": [{"t": 0, "ratio": "0.6"}, {"t": 1, "ratio": "0.4"}],
        "confirmed_by": 7,
        "confirmed_at": "2026-10-09T00:00:00+00:00",
    }
    same_user = dict(base, confirmed_at="2026-10-10T00:00:00+00:00")
    other_user = dict(base, confirmed_by=9)
    other_period = dict(base, construction_period=0)
    other_pay = dict(base, construction_payments=[{"t": 0, "ratio": "1"}])
    assert _evaluation_identity(same_user) == _evaluation_identity(base)
    assert _evaluation_identity(other_user) != _evaluation_identity(base)
    assert _evaluation_identity(other_period) != _evaluation_identity(base)
    assert _evaluation_identity(other_pay) != _evaluation_identity(base)


def test_submit_operation_years_must_match_project(client, db):
    from auth_helpers import make_user
    from test_task_config_revision import _prepare_project, _save_config

    owner = make_user(db, "owner_horizon")
    pid = _prepare_project(client, db, owner, operation_years=1)
    rev = _save_config(client, pid, owner)
    response = _post(client, pid, owner, {"config_revision": rev}, "years", evaluation=_k1n2())
    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == "TASK-REQ-015"
    assert error["params"]["baseline_operation_years"] == 1
