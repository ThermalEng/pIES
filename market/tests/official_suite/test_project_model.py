"""项目级线性模型与 MPS writer 契约测试(0.8f-B)。

覆盖最小真实装配的变量、目标、技术约束、连接守恒、规划约束、
财务/计费项、t-1 初值、Big-M binary、确定性字节与非仿射拒绝。
只测公开行为，不测私有实现细节。
"""

from __future__ import annotations

import json

import pytest  # type: ignore[import-untyped]
from _compiler_testkit import (
    build_project_model,
    finance_component_declarations,
    inline_assembly_doc,
)
from device_testkit import get_device
from iesplan.assembly.contracts import ValidatedAssemblyArtifact, ValidationReceipt
from iesplan.computation import CalculationConfig, MaterializedSet, materialize_non_predictive_series
from iesplan.core.expression import ExpressionError
from iesplan.core.units import to_si as _to_internal
from iesplan.core.yamlmini import load as yaml_load
from iesplan.devices.parser import parse_device_model_v2
from iesplan.finance import FinanceProfile, merge_effective
from iesplan.modeling import build_math_contribution
from milp.linear import (
    LinearConstraint,
    LinearExpression,
    LinearModel,
    LinearVariable,
    LoweringUnsupportedError,
)
from milp.mps import write_mps

HEATER_YAML = """
schema: ies.device-model
schema_version: "1.0.0"
device: {id: acme.device.heater, category: conversion, names: {zh-CN: 加热器, en-US: Heater}}
properties:
  efficiency: {value: 0.9, unit: "1", valid_range: {minimum: 0, maximum: 1}}
interfaces:
  electricity_in: {type: in, carrier: electricity, unit: kW, valid_range: {minimum: 0, maximum: null}}
  heat_out: {type: out, carrier: heat, unit: kW, valid_range: {minimum: 0, maximum: null}}
equations:
  variables: {}
  relations:
    - id: conversion
      expression: "heat_out[t] = electricity_in[t] * efficiency"
"""

TANK_YAML = """
schema: ies.device-model
schema_version: "1.0.0"
device: {id: acme.device.tank, category: storage, names: {zh-CN: 罐, en-US: Tank}}
properties:
  soc0: {value: 0.5, unit: "1", valid_range: {minimum: 0, maximum: 1}}
  rated_kw: {value: 50, unit: kW, valid_range: {minimum: 0, maximum: 1000}}
  step_c: {value: 1, unit: "1", valid_range: {minimum: 0, maximum: 10}}
interfaces:
  flow: {type: predefined, carrier: heat, unit: kW, valid_range: {minimum: 0, maximum: null}}
equations:
  variables:
    soc: {unit: "1", valid_range: {minimum: 0, maximum: 1}, initial: {property_ref: soc0}}
  relations:
    - id: soc_step
      expression: "soc[t] = soc[t-1] + flow[t] * step_c"
"""

LOAD_YAML = """
schema: ies.device-model
schema_version: "1.0.0"
device: {id: acme.device.load, category: load, names: {zh-CN: 负荷, en-US: Load}}
properties: {}
interfaces:
  heat_in: {type: in, carrier: heat, unit: kW, valid_range: {minimum: 0, maximum: null}}
  heat_demand: {type: predefined, carrier: heat, unit: kW, valid_range: {minimum: 0, maximum: null}}
equations:
  variables: {}
  relations:
    - id: serve
      expression: "heat_in[t] = heat_demand[t]"
"""

HUB_YAML = """
schema: ies.device-model
schema_version: "1.0.0"
device: {id: acme.device.hub, category: conversion, names: {zh-CN: 枢纽, en-US: Hub}}
properties: {}
interfaces:
  charge: {type: in, carrier: electricity, unit: kW, valid_range: {minimum: 0, maximum: 100}}
  discharge: {type: in, carrier: electricity, unit: kW, valid_range: {minimum: 0, maximum: 100}}
equations:
  variables: {}
  relations:
    - id: exclusivity
      expression: "charge[t] * discharge[t] = 0"
"""

BILINEAR_YAML = """
schema: ies.device-model
schema_version: "1.0.0"
device: {id: acme.device.bl, category: conversion, names: {zh-CN: 双线性, en-US: Bilinear}}
properties: {}
interfaces:
  x: {type: in, carrier: electricity, unit: kW, valid_range: {minimum: 0, maximum: null}}
  y: {type: out, carrier: electricity, unit: kW, valid_range: {minimum: 0, maximum: null}}
  z: {type: in, carrier: electricity, unit: kW, valid_range: {minimum: 0, maximum: null}}
equations:
  variables: {}
  relations:
    - id: bilin
      expression: "y[t] = x[t] * z[t]"
"""

POINTS = 8760


def _finance_payload() -> dict:
    return {
        "schema": "ies.finance-profile",
        "schema_version": "1.0.0",
        "profile": {
            "id": "cn-north-demo",
            "region": "CN-North",
            "currency": "CNY",
            "base_year": 2025,
            "price_basis": "tax_inclusive",
        },
        "credit_pools": {},
        "tax_categories": {
            "cap_equip": {
                "kind": "capital",
                "display_name": "通用设备资本化",
                "vat_rate": {"value": "0", "unit": "1"},
                "deductible_ratio": {"value": "1", "unit": "1"},
                "credit_pool": None,
                "depreciation": {
                    "method": "straight_line",
                    "life_years": 20,
                    "residual_ratio": {"value": "0.05", "unit": "1"},
                    "salvage_recovery": False,
                },
            },
            "op_elec": {
                "kind": "operating",
                "display_name": "电力能源购售",
                "vat_rate": {"value": "0", "unit": "1"},
                "deductible_ratio": {"value": "1", "unit": "1"},
                "credit_pool": None,
                "cit_included": True,
            },
            "op_heat": {
                "kind": "operating",
                "display_name": "热力能源购售",
                "vat_rate": {"value": "0", "unit": "1"},
                "deductible_ratio": {"value": "1", "unit": "1"},
                "credit_pool": None,
                "cit_included": True,
            },
            "op_maint": {
                "kind": "operating",
                "display_name": "运行维护费用",
                "vat_rate": {"value": "0", "unit": "1"},
                "deductible_ratio": {"value": "1", "unit": "1"},
                "credit_pool": None,
                "cit_included": True,
            },
        },
        "surtaxes": {},
        "income_tax": {
            "enabled": False,
            "rate": {"value": "0.25", "unit": "1"},
            "loss_carryforward_years": 5,
            "opening_losses": [],
        },
        "net_cashflows": {},
        "amounts": {},
        "cash_movements": {},
        "assets": {},
    }


FINANCE_PAYLOAD = _finance_payload()


def _contribution(yaml_text: str):
    result = parse_device_model_v2(yaml_load(yaml_text), file="test.yaml")
    assert result.ok, result.diagnostics
    built = build_math_contribution(result.document)
    assert built.ok, built.diagnostics
    return built.contribution


def _artifact_doc(
    *,
    operation_years: int = 1,
    bilinear: bool = False,
    tariff_direction: str = "purchase",
    tariff_kind: str = "constant",
) -> dict:
    pricing: dict
    if tariff_kind == "constant":
        pricing = {"kind": "constant", "value": {"value": "0.7", "unit": "CNY/kWh"}}
    else:
        pricing = {
            "kind": "time_series",
            "mode": "data_full",
            "path": "datasets/v1.csv",
            "column": "price",
            "content": {"object_id": "b" * 64, "media_type": "text/csv"},
            "series_meta": {
                "resolution": "1h",
                "point_count": POINTS,
                "unit": "CNY/kWh",
            },
        }
    devices: dict = {
        "heater1": {
            "definition": {"id": "acme.device.heater"},
            "asset_origin": "existing",
            "properties": {},
            "predefined_interfaces": {},
        },
        "tank1": {
            "definition": {"id": "acme.device.tank"},
            "asset_origin": "new",
            "properties": {"rated_kw": {"value": 60, "unit": "kW"}},
            "predefined_interfaces": {"flow": {"mode": "constant", "value": 5}},
            "economics": {
                "maintenance": [
                    {
                        "id": "annual_om",
                        "kind": "annual_constant",
                        "tax_category": "op_maint",
                        "property": "rated_kw",
                        "unit_cost": {"value": "35", "unit": "CNY/kW/a"},
                    },
                    {
                        "id": "var_om",
                        "kind": "interface_flow",
                        "tax_category": "op_maint",
                        "interface": "flow",
                        "aggregation": "integrate_positive",
                        "unit_cost": {"value": "0.01", "unit": "CNY/kWh"},
                    },
                ],
            },
        },
        "load1": {
            "definition": {"id": "acme.device.load"},
            "asset_origin": "existing",
            "properties": {},
            "predefined_interfaces": {
                "heat_demand": {"mode": "constant", "value": 7}
            },
            "economics": {
                "energy_tariffs": {
                    "heat_in": {
                        "direction": tariff_direction,
                        "tax_category": "op_heat",
                        "aggregation": "integrate_positive",
                        "pricing": pricing,
                    },
                },
            },
        },
    }
    if bilinear:
        devices["bl1"] = {
            "definition": {"id": "acme.device.bl"},
            "asset_origin": "existing",
            "properties": {},
            "predefined_interfaces": {},
        }
    else:
        devices["hub1"] = {
            "definition": {"id": "acme.device.hub"},
            "asset_origin": "existing",
            "properties": {},
            "predefined_interfaces": {},
        }
    tariff_ident = (
        "load1__heat_in__energy_purchase"
        if tariff_direction == "purchase"
        else "load1__heat_in__energy_sale"
    )
    return {
        "schema": "ies.assembly",
        "schema_version": "1.0.0",
        "assembly": {"id": "mini", "name": "最小真实装配"},
        "outputs": {"series": [], "metrics": []},
        "project_baseline": {
            "resolution": "1h", "start_year": 2026, "operation_years": operation_years, "scenario_mode": "single",
        },
        "devices": devices,
        "connections": {
            "link1": {"from": "heater1.heat_out", "to": "load1.heat_in"},
        },
        "finance": {
            "ref": {
                "kind": "object",
                "object_id": "obj-finance",
                "media_type": "application/yaml",
            },
            "profile_id": "cn-north-demo",
        },
        "planning": {
            "objective": {
                "sense": "minimize",
                "expression": f"tank1__maintenance + {tariff_ident}",
            },
            "variables": {
                "tank_cap": {
                    "device_ref": "tank1",
                    "parameter": "rated_kw",
                    "lower_bound": "0",
                    "upper_bound": "500",
                    "unit": "kW",
                },
            },
            "constraints": {
                "om_cap": {
                    "type": "scalar_relation",
                    "expression": "tank_cap <= 400 kW",
                },
                "om_off": {
                    "type": "scalar_relation",
                    "expression": "tank_cap >= 0 kW",
                    "enabled": False,
                },
            },
        },
    }


def _evaluation_n(n: int):
    """合成评价确认（K=0、E=N，无付款，冻结值直传）。"""
    from iesplan.finance import EvaluationInput

    return EvaluationInput(
        evaluation_years=n,
        construction_period=0,
        operation_years=n,
        discount_rate=0.08,
        construction_payments=(),
    )


def _inputs(
    *,
    bilinear: bool = False,
    tariff_direction: str = "purchase",
    tariff_kind: str = "constant",
    prices: tuple = (),
    objective: str | None = None,
):
    doc = _artifact_doc(
        bilinear=bilinear,
        tariff_direction=tariff_direction,
        tariff_kind=tariff_kind,
    )
    if objective is not None:
        doc["planning"]["objective"]["expression"] = objective
    artifact = ValidatedAssemblyArtifact(
        canonical_text=json.dumps(doc), receipt=ValidationReceipt(),
    )
    yamls = {
        "heater1": HEATER_YAML,
        "tank1": TANK_YAML,
        "load1": LOAD_YAML,
    }
    yamls["bl1" if bilinear else "hub1"] = BILINEAR_YAML if bilinear else HUB_YAML
    models = {
        inst: _contribution(text)
        for inst, text in yamls.items()
        if inst in doc["devices"]
    }
    finance = merge_effective(
        FinanceProfile.from_dict(_finance_payload()), None
    )
    result = materialize_non_predictive_series(artifact, {}, operation_years=1)
    if prices:
        result = MaterializedSet(
            operation_years=result.operation_years,
            series=result.series,
            prices=prices,
        )
    config = CalculationConfig(
        mode="planning",
        generator="ies.generator.highs_milp@1.4.1",
        solver="ies.solver.highs@1.16.1",
        precision="medium",
        time_limit_seconds=600,
        outputs=["solution"],
    )
    return artifact, models, result, finance, config, _evaluation_n(1)


def _price_values(head: tuple) -> tuple:
    """8760 点价格序列：头部取给定值，其余补 0.5（与声明元数据同长）。"""
    assert len(head) <= POINTS
    return tuple(head) + (0.5,) * (POINTS - len(head))


def _priced_inputs(direction: str, head: tuple, objective: str):
    """时变价格直接输入：load1.heat_in 改 time_series + 第三项价格区。"""
    from iesplan.computation import MaterializedPriceSeries

    prices = (
        MaterializedPriceSeries(
            price_id="load1__heat_in",
            point_count=POINTS,
            resolution="1h",
            unit="CNY/kWh",
            values=_price_values(head),
            source={"kind": "price_series", "object_id": "b" * 64},
        ),
    )
    return _inputs(
        tariff_direction=direction,
        tariff_kind="time_series",
        prices=prices,
        objective=objective,
    )


def _build():
    artifact, models, materialized, finance, config, evaluation = _inputs()
    return build_project_model(artifact, models, materialized, finance, config, evaluation)


@pytest.fixture(scope="module")
def built():
    """模块内共享一次完整构建（确定性由专测另行双构建验证）。"""
    return _build()


def _row(model, name):
    for row in model.constraints:
        if row.name == name:
            return row
    raise AssertionError(f"约束行缺失: {name}")


def _coeffs(expr) -> dict:
    return {key[0]: coeff for key, coeff in expr.terms}


def test_project_inventory_counts(built) -> None:
    model, units, _ = built
    # 首年建设：单个建设容量变量，无在产变量与累加定义行。
    assert len(model.variables) == 61321
    # Three unconnected ports now retain an explicit closure row per step.
    assert len(model.constraints) == 52561 + 3 * POINTS
    assert len([row for row in model.constraints if row.name.startswith("closed__")]) == 3 * POINTS
    assert model.sense == "minimize"
    assert "tank_cap" in units
    assert units["tank_cap"] == "kW"
    assert units["heater1__electricity_in__t0"] == "kW"
    assert not any(name.endswith("__mutex") for name in units)


def _build_with_objective(expression: str):
    """以替换目标表达式的真实装配走完整构造（公开行为）。"""
    artifact, models, materialized, finance, config, evaluation = _inputs(objective=expression)
    return build_project_model(artifact, models, materialized, finance, config, evaluation)


def test_objective_dimensionless_ratio_reports_unit_one() -> None:
    """tank_cap / 1 kW：无量纲目标记 "1"，系数为真实降级值。"""
    model, _, objective_unit = _build_with_objective("tank_cap / 1 kW")
    assert objective_unit == "1"
    assert _coeffs(model.objective) == {"tank_cap": pytest.approx(0.001)}


def test_objective_constant_power_reports_si() -> None:
    """纯常量 1 kW：功率取 SI 基准 W，常数即内部值。"""
    model, _, objective_unit = _build_with_objective("1 kW")
    assert objective_unit == "W"
    assert model.objective.terms == ()
    assert model.objective.constant == pytest.approx(1000.0)


def test_objective_power_var_reports_si() -> None:
    """kW 变量目标：功率取 SI 基准 W，系数为真实降级值。"""
    model, _, objective_unit = _build_with_objective("tank_cap")
    assert objective_unit == "W"
    assert _coeffs(model.objective) == {"tank_cap": pytest.approx(1.0)}


def test_objective_scaled_power_keeps_si() -> None:
    """tank_cap * 2：无量纲常量缩放不改变量纲与报告单位。"""
    model, _, objective_unit = _build_with_objective("tank_cap * 2")
    assert objective_unit == "W"
    assert _coeffs(model.objective) == {"tank_cap": pytest.approx(2.0)}


def test_objective_exotic_dimension_rejected() -> None:
    """复合量纲（CNY/年）无可报告业务单位，超出首版能力明确拒绝。"""
    artifact, models, materialized, finance, config, evaluation = _inputs(
        objective="tank1__maintenance / 1 year"
    )
    with pytest.raises(LoweringUnsupportedError):
        build_project_model(artifact, models, materialized, finance, config, evaluation)


def test_objective_inverse_power_rejected() -> None:
    """1 / 1 kW 根量纲为 power^-1（非无量纲），明确拒绝。"""
    artifact, models, materialized, finance, config, evaluation = _inputs(objective="1 / 1 kW")
    with pytest.raises(LoweringUnsupportedError):
        build_project_model(artifact, models, materialized, finance, config, evaluation)


def test_objective_power_per_year_rejected() -> None:
    """tank_cap / 1 year 根量纲为 power·time^-1（非 power），明确拒绝。"""
    artifact, models, materialized, finance, config, evaluation = _inputs(objective="tank_cap / 1 year")
    with pytest.raises(LoweringUnsupportedError):
        build_project_model(artifact, models, materialized, finance, config, evaluation)


def test_objective_finance_and_tariff_terms(built) -> None:
    model, _, objective_unit = built
    coeffs = _coeffs(model.objective)
    # 年费率 SI 归一后 × 1 year(31536000s) → 0.035 CNY/W。
    # 首年建设：目标直接引用建设容量变量。
    assert coeffs["tank_cap"] == pytest.approx(0.035, rel=1e-9)
    # 购能价 0.7 CNY/kWh → 每瓦负荷流量 0.0007 CNY
    assert coeffs["load1__heat_in__t0"] == pytest.approx(0.0007, rel=1e-9)
    assert coeffs["load1__heat_in__t8759"] == pytest.approx(0.0007, rel=1e-9)
    # 周期可变 O&M 全落常数偏移：8760 × 5000W × 3600s × 0.01/3.6e6
    _, offset = write_mps(model)
    assert offset == pytest.approx(438.0, rel=1e-9)
    # 1 year * annual_fixed_om 与附加金额项合并后仍为金额，取财务币种。
    assert objective_unit == "CNY"


def test_tech_rows_balance_and_initial(built) -> None:
    model, _, _ = built
    row = _row(model, "heater1__conversion__t0")
    assert _coeffs(row.expression) == {
        "heater1__heat_out__t0": 1.0,
        "heater1__electricity_in__t0": pytest.approx(-0.9),
    }
    balance = _row(model, "bus__heat__0__t0")
    assert _coeffs(balance.expression) == {
        "heater1__heat_out__t0": 1.0,
        "load1__heat_in__t0": -1.0,
    }
    serve = _row(model, "load1__serve__t0")
    assert _coeffs(serve.expression) == {"load1__heat_in__t0": 1.0}
    assert serve.expression.constant == pytest.approx(-7000.0)
    first = _row(model, "tank1__soc_step__t0")
    assert _coeffs(first.expression) == {"tank1__soc__t0": 1.0}
    assert first.expression.constant == pytest.approx(-5000.5)
    later = _row(model, "tank1__soc_step__t3")
    assert _coeffs(later.expression) == {
        "tank1__soc__t3": 1.0,
        "tank1__soc__t2": -1.0,
    }
    planning = _row(model, "om_cap")
    assert (planning.sense, planning.rhs) == ("le", 0.0)
    assert _coeffs(planning.expression) == {"tank_cap": 1.0}
    assert planning.expression.constant == pytest.approx(-400000.0)
    assert "om_off" not in {row.name for row in model.constraints}


def test_mutex_binary_and_bounds(built) -> None:
    model, _, _ = built
    by_name = {var.name: var for var in model.variables}
    binary = by_name["hub1__exclusivity__mutex__t5"]
    assert (binary.lower, binary.upper, binary.kind) == (0.0, 1.0, "binary")
    rows = {row.name: row for row in model.constraints}
    assert _coeffs(rows["hub1__exclusivity__mutex_x__t5"].expression) == {
        "hub1__charge__t5": 1.0,
        "hub1__exclusivity__mutex__t5": -100000.0,
    }
    assert rows["hub1__exclusivity__mutex_y__t5"].rhs == pytest.approx(100000.0)


def test_mps_deterministic_bytes() -> None:
    first, _, _ = _build()
    second, _, _ = _build()
    first_text, first_offset = write_mps(first)
    second_text, second_offset = write_mps(second)
    assert first_text == second_text
    assert first_offset == pytest.approx(second_offset)
    assert first_text.startswith("NAME          IES_MILP\nROWS\n N  OBJ\n")
    assert "\nOBJSENSE\n MIN\nENDATA\n" in first_text
    assert " BV       BND1  hub1__exclusivity__mutex__t5\n" in first_text
    assert "bus__heat__0__t0" in first_text


SRC_YAML = """
schema: ies.device-model
schema_version: "1.0.0"
device: {id: acme.device.src, category: boundary, names: {zh-CN: 电源, en-US: Source}}
properties: {}
interfaces:
  power_out: {type: out, carrier: electricity, unit: kW, valid_range: {minimum: 0, maximum: null}}
equations:
  variables:
    dispatch: {unit: kW, valid_range: {minimum: 0, maximum: null}}
  relations:
    - id: follow
      expression: "power_out[t] = dispatch[t]"
"""

GEN_YAML = """
schema: ies.device-model
schema_version: "1.0.0"
device: {id: acme.device.gen, category: generation, names: {zh-CN: 机组, en-US: Unit}}
properties:
  cap_kw: {value: 60, unit: kW, valid_range: {minimum: 0, maximum: 1000}}
  floor_kw: {value: 5, unit: kW, valid_range: {minimum: 0, maximum: 1000}}
  spare_kw: {value: 20, unit: kW, valid_range: {minimum: 0, maximum: 1000}}
interfaces:
  power_out: {type: out, carrier: electricity, unit: kW, valid_range: {minimum: {property_ref: floor_kw}, maximum: {property_ref: cap_kw}}}
equations:
  variables:
    dispatch: {unit: kW, valid_range: {minimum: 0, maximum: {property_ref: cap_kw}}}
    spare: {unit: kW, valid_range: {minimum: 0, maximum: {property_ref: spare_kw}}}
  relations:
    - id: follow
      expression: "power_out[t] = dispatch[t]"
"""


def _island_doc() -> dict:
    devices = {}
    for inst, did in (
        ("srcA", "acme.device.src"), ("srcB", "acme.device.src"),
        ("heaterA", "acme.device.heater"), ("heaterB", "acme.device.heater"),
        ("load1", "acme.device.load"),
    ):
        devices[inst] = {
            "definition": {"id": did},
            "asset_origin": "existing",
            "properties": {},
            "predefined_interfaces": (
                {"heat_demand": {"mode": "constant", "value": 7}}
                if inst == "load1" else {}
            ),
            **(
                {
                    "economics": {
                        "energy_tariffs": {
                            "heat_in": {
                                "direction": "purchase",
                                "tax_category": "op_heat",
                                "aggregation": "integrate_positive",
                                "pricing": {
                                    "kind": "constant",
                                    "value": {"value": "0.7", "unit": "CNY/kWh"},
                                },
                            },
                        },
                    },
                }
                if inst == "load1" else {}
            ),
        }
    return {
        "schema": "ies.assembly",
        "schema_version": "1.0.0",
        "assembly": {"id": "islands", "name": "双电岛共热网"},
        "outputs": {"series": [], "metrics": []},
        "project_baseline": {
            "resolution": "1h", "start_year": 2026, "operation_years": 1, "scenario_mode": "single",
        },
        "devices": devices,
        "connections": {
            "island1": {"from": "srcA.power_out", "to": "heaterA.electricity_in"},
            "island2": {"from": "srcB.power_out", "to": "heaterB.electricity_in"},
            "heat1": {"from": "heaterA.heat_out", "to": "load1.heat_in"},
            "heat2": {"from": "heaterB.heat_out", "to": "load1.heat_in"},
        },
        "finance": {
            "ref": {
                "kind": "object",
                "object_id": "obj-finance",
                "media_type": "application/yaml",
            },
            "profile_id": "cn-north-demo",
        },
        "planning": {
            "objective": {
                "sense": "minimize",
                "expression": "load1__heat_in__energy_purchase",
            },
            "variables": {},
            "constraints": {},
        },
    }


def _island_inputs():
    doc = _island_doc()
    artifact = ValidatedAssemblyArtifact(
        canonical_text=json.dumps(doc), receipt=ValidationReceipt(),
    )
    yamls = {
        "srcA": SRC_YAML, "srcB": SRC_YAML,
        "heaterA": HEATER_YAML, "heaterB": HEATER_YAML,
        "load1": LOAD_YAML,
    }
    models = {inst: _contribution(text) for inst, text in yamls.items()}
    finance = merge_effective(FinanceProfile.from_dict(FINANCE_PAYLOAD), None)
    result = materialize_non_predictive_series(artifact, {}, operation_years=1)
    config = CalculationConfig(
        mode="planning",
        generator="ies.generator.highs_milp@1.4.1",
        solver="ies.solver.highs@1.16.1",
        precision="medium",
        time_limit_seconds=600,
        outputs=["solution"],
    )
    return artifact, models, result, finance, config, _evaluation_n(1)


def test_buses_split_per_carrier_components() -> None:
    """两电岛经各自转换设备共用热网：electricity 仍两条母线行。

    旧全局连通实现会把五台设备合并，只产生一条 electricity 行。
    """
    artifact, models, materialized, finance, config, evaluation = _island_inputs()
    model, _, _ = build_project_model(artifact, models, materialized, finance, config, evaluation)
    by_name = {row.name: row for row in model.constraints}
    elec = {
        name: by_name[name] for name in by_name
        if name.startswith("bus__electricity__") and name.endswith("__t0")
    }
    assert len(elec) == 2
    varsets = [_coeffs(row.expression) for row in elec.values()]
    assert set(varsets[0]) & set(varsets[1]) == set()
    flat = {}
    for coeffs in varsets:
        flat.update(coeffs)
    assert flat["srcA__power_out__t0"] == 1.0
    assert flat["heaterA__electricity_in__t0"] == -1.0
    assert flat["srcB__power_out__t0"] == 1.0
    assert flat["heaterB__electricity_in__t0"] == -1.0
    heat = {
        name: by_name[name] for name in by_name
        if name.startswith("bus__heat__") and name.endswith("__t0")
    }
    assert len(heat) == 1
    assert _coeffs(next(iter(heat.values())).expression) == {
        "heaterA__heat_out__t0": 1.0,
        "heaterB__heat_out__t0": 1.0,
        "load1__heat_in__t0": -1.0,
    }


def _gen_inputs():
    doc = _island_doc()
    doc["assembly"] = {"id": "gen", "name": "规划接管容量"}
    doc["devices"] = {
        "gen1": {
            "definition": {"id": "acme.device.gen"},
            "asset_origin": "new",
            "properties": {},
            "predefined_interfaces": {},
            "economics": {
                "maintenance": [
                    {
                        "id": "annual_om",
                        "kind": "annual_constant",
                        "tax_category": "op_maint",
                        "property": "cap_kw",
                        "unit_cost": {"value": "35", "unit": "CNY/kW/a"},
                    },
                    {
                        "id": "var_om",
                        "kind": "interface_flow",
                        "tax_category": "op_maint",
                        "interface": "power_out",
                        "aggregation": "integrate_positive",
                        "unit_cost": {"value": "0.01", "unit": "CNY/kWh"},
                    },
                ],
            },
        },
    }
    doc["connections"] = {}
    doc["planning"] = {
        "objective": {
            "sense": "minimize",
            "expression": "gen1__maintenance",
        },
        "variables": {
            "gen_cap": {
                "device_ref": "gen1",
                "parameter": "cap_kw",
                "lower_bound": "0",
                "upper_bound": "500",
                "unit": "kW",
            },
            "gen_floor": {
                "device_ref": "gen1",
                "parameter": "floor_kw",
                "lower_bound": "10",
                "upper_bound": "500",
                "unit": "kW",
            },
            "spare_cap": {
                "device_ref": "gen1",
                "parameter": "spare_kw",
                "lower_bound": "0",
                "upper_bound": None,
                "unit": "kW",
            },
        },
        "constraints": {},
    }
    artifact = ValidatedAssemblyArtifact(
        canonical_text=json.dumps(doc), receipt=ValidationReceipt(),
    )
    models = {"gen1": _contribution(GEN_YAML)}
    finance = merge_effective(FinanceProfile.from_dict(FINANCE_PAYLOAD), None)
    result = materialize_non_predictive_series(artifact, {}, operation_years=1)
    config = CalculationConfig(
        mode="planning",
        generator="ies.generator.highs_milp@1.4.1",
        solver="ies.solver.highs@1.16.1",
        precision="medium",
        time_limit_seconds=600,
        outputs=["solution"],
    )
    return artifact, models, result, finance, config, _evaluation_n(1)


def test_planning_takeover_bounds_follow_planning_var() -> None:
    """被规划接管的额定界随规划变量：实例 60kW 不得锁死流量。

    旧实现用实例常数作界且无容量行；新行为静态界取规划界，
    并为每个 step 生成对规划变量的容量约束。缺失安全界保持 None。
    """
    artifact, models, materialized, finance, config, evaluation = _gen_inputs()
    model, _, _ = build_project_model(artifact, models, materialized, finance, config, evaluation)
    by_var = {var.name: var for var in model.variables}
    assert by_var["gen1__power_out__t0"].upper == pytest.approx(500000.0)
    assert by_var["gen1__power_out__t0"].lower == pytest.approx(10000.0)
    assert by_var["gen1__dispatch__t0"].upper == pytest.approx(500000.0)
    # P2: 规划未给上界时保留模型硬上界 1000 kW (1000000 W)
    assert by_var["gen1__spare__t0"].upper == pytest.approx(1000000.0)
    rows = {row.name: row for row in model.constraints}
    # 首年建设：全期所有 step 的容量行引用同一建设容量变量。
    cap = rows["gen1__power_out__plan_max__t0"]
    assert (cap.sense, cap.rhs) == ("le", 0.0)
    assert _coeffs(cap.expression) == {
        "gen1__power_out__t0": 1.0, "gen_cap": -1.0,
    }
    late = rows["gen1__power_out__plan_max__t8759"]
    assert _coeffs(late.expression) == {
        "gen1__power_out__t8759": 1.0, "gen_cap": -1.0,
    }
    floor = rows["gen1__power_out__plan_min__t0"]
    assert (floor.sense, floor.rhs) == ("ge", 0.0)
    assert _coeffs(floor.expression) == {
        "gen1__power_out__t0": 1.0, "gen_floor": -1.0,
    }
    inner = rows["gen1__dispatch__plan_max__t0"]
    assert _coeffs(inner.expression) == {
        "gen1__dispatch__t0": 1.0, "gen_cap": -1.0,
    }
    assert "gen1__spare__plan_max__t0" in rows


def _gen_fixed_inputs():
    """首年建设 + 正固定费输入（必建变量，下界 10 > 0）。

    在 gen1.economics 追加 construction 项：固定 900000 CNY 计一次，
    容量线性 3500 CNY/kW 跟随建设量。返回 (model, decls)。
    """
    _artifact, models, _materialized, finance, config, _ = _gen_inputs()
    doc = json.loads(_artifact.canonical_text)
    doc["planning"]["variables"] = {
        "gen_cap": {
            "device_ref": "gen1",
            "parameter": "cap_kw",
            "lower_bound": "10",
            "upper_bound": "500",
            "unit": "kW",
        },
    }
    doc["devices"]["gen1"]["economics"]["construction"] = [
        {
            "id": "equip",
            "tax_category": "cap_equip",
            "fixed": {"value": "900000", "unit": "CNY"},
            "linear": [
                {
                    "property": "cap_kw",
                    "unit_cost": {"value": "3500", "unit": "CNY/kW"},
                },
            ],
        },
    ]
    artifact = ValidatedAssemblyArtifact(
        canonical_text=json.dumps(doc), receipt=ValidationReceipt(),
    )
    materialized = materialize_non_predictive_series(
        artifact, {}, operation_years=1,
    )
    model, _, _ = build_project_model(
        artifact, models, materialized, finance, config, _evaluation_n(1)
    )
    decls = finance_component_declarations(
        artifact, models, materialized, finance, _evaluation_n(1)
    )
    return model, decls


def test_mandatory_fixed_charge_counted_once() -> None:
    """必建变量 + 正固定费：固定费按常数计一次，容量费跟随建设量。"""
    _, decls = _gen_fixed_inputs()
    upfront = decls["gen1__construction"]
    assert upfront["unit"] == "CNY"
    assert upfront["caliber"] == "upfront"
    assert upfront["constant"] == pytest.approx(900000.0)
    assert upfront["terms"] == {"gen_cap": pytest.approx(3.5)}
    assert decls["gen1__construction__equip"] == upfront


def test_single_build_om_ident_is_annual_rate() -> None:
    """1.8.0 单年运行下 annual_constant 维护项标识符为整期金额（N=1 年金额）。"""
    artifact, models, materialized, finance, _, _ = _gen_inputs()
    decls = finance_component_declarations(
        artifact, models, materialized, finance, _evaluation_n(1)
    )
    annual = decls["gen1__maintenance__annual_om"]
    assert annual["unit"] == "CNY"
    assert annual["caliber"] == "period"
    rate_yr = _to_internal(35.0, "CNY/kW/a") * 31536000.0
    assert annual["terms"] == {"gen_cap": pytest.approx(rate_yr)}
    assert annual["constant"] == pytest.approx(0.0)


def test_single_build_one_year_goal_amount() -> None:
    """目标写 1 year 时得到一年金额（年费率归一 × 建设量）。

    年费率归一后 ×1 年 = 每瓦 0.035 CNY。
    """
    artifact, models, materialized, finance, config, evaluation = _gen_inputs()
    model, _, _ = build_project_model(artifact, models, materialized, finance, config, evaluation)
    coeffs = _coeffs(model.objective)
    assert coeffs["gen_cap"] == pytest.approx(0.035)


def _static_om_decls(evaluation_years: int):
    """无年度变量输入：额定容量走静态常量路径（供静态年率锁定）。"""
    doc = _artifact_doc(operation_years=evaluation_years)
    doc["planning"] = {"objective": {"sense": "minimize", "expression": "0"}, "variables": {}}
    artifact = ValidatedAssemblyArtifact(
        canonical_text=json.dumps(doc), receipt=ValidationReceipt(),
    )
    yamls = {
        "heater1": HEATER_YAML,
        "tank1": TANK_YAML,
        "load1": LOAD_YAML,
        "hub1": HUB_YAML,
    }
    models = {inst: _contribution(text) for inst, text in yamls.items()}
    finance = merge_effective(FinanceProfile.from_dict(_finance_payload()), None)
    materialized = materialize_non_predictive_series(
        artifact, {}, operation_years=evaluation_years,
    )
    return finance_component_declarations(
        artifact, models, materialized, finance, _evaluation_n(evaluation_years)
    )


def test_empty_series_builds_full_two_year_horizon_from_evaluation() -> None:
    """空序列多年时域由评价确认取值：N=2 空序列仍建 17520 步完整模型。"""
    doc = _artifact_doc(operation_years=2)
    artifact = ValidatedAssemblyArtifact(
        canonical_text=json.dumps(doc), receipt=ValidationReceipt(),
    )
    models = {
        inst: _contribution(text)
        for inst, text in {
            "heater1": HEATER_YAML,
            "tank1": TANK_YAML,
            "load1": LOAD_YAML,
            "hub1": HUB_YAML,
        }.items()
        if inst in doc["devices"]
    }
    finance = merge_effective(FinanceProfile.from_dict(_finance_payload()), None)
    materialized = materialize_non_predictive_series(artifact, {}, operation_years=2)
    assert {s.point_count for s in materialized.series} == {17520}
    config = CalculationConfig(
        mode="planning",
        generator="ies.generator.highs_milp@1.4.1",
        solver="ies.solver.highs@1.16.1",
        precision="medium",
        time_limit_seconds=600,
        outputs=["solution"],
    )
    model, _, _ = build_project_model(
        artifact, models, materialized, finance, config, _evaluation_n(2)
    )
    steps = sorted(
        int(name.rsplit("__t", 1)[1]) for name in {v.name for v in model.variables} if "__t" in name
    )
    assert steps[-1] == 2 * 8760 - 1


def test_static_capacity_om_stays_constant_annual_rate() -> None:
    """1.8.0 静态容量维护项按运行年数累计全期金额（60kW × 35 CNY/kW/a × N）。"""
    per_year = _to_internal(60.0, "kW") * _to_internal(35.0, "CNY/kW/a") * 31536000.0
    for years in (1, 2):
        annual = _static_om_decls(years)["tank1__maintenance__annual_om"]
        assert dict(annual["terms"]) == {}
        assert annual["constant"] == pytest.approx(per_year * years)


_PV_TEMP_YAML = """
schema: ies.device-model
schema_version: "1.0.0"
device:
  id: acme.device.pv_temp_derating
  category: generation
  names: {zh-CN: 温度折减光伏, en-US: Temp-Derating PV}
properties:
  rated_capacity_kwp: {value: 50, unit: kWp, valid_range: {minimum: 0, maximum: 1000000}}
  reference_irradiance: {value: 1000, unit: W/m2, valid_range: {minimum: 1, maximum: null}}
  temp_coeff: {value: -0.004, unit: "1", valid_range: {minimum: -0.01, maximum: 0}}
  stc_reference_temperature: {value: 298.15, unit: K, valid_range: {minimum: 0, maximum: null}}
interfaces:
  solar_irradiance: {type: predefined, carrier: solar, unit: W/m2, valid_range: {minimum: 0, maximum: 2000}}
  ambient_temperature: {type: predefined, carrier: environment, unit: "°C", valid_range: {minimum: -50, maximum: 60}}
  electric_out: {type: out, carrier: electricity, unit: kW, valid_range: {minimum: 0, maximum: null}}
equations:
  variables: {}
  relations:
    - id: pv_generation
      expression: "electric_out[t] = rated_capacity_kwp * solar_irradiance[t] / reference_irradiance * (1 + temp_coeff * (ambient_temperature[t] - stc_reference_temperature))"
"""


def _pv_25c_inputs():
    """25°C 恒温＋标准辐照的带温度折减 PV 输入（温度折减应为零）。

    额定 50kWp、辐照恒为参考值 1000W/m²、环境恒为 25°C，
    `temp_coeff` 取非零值 −0.004（不得以 0 绕开），专门回归验证
    °C 声明单位接口不被错误转换为 K 后再减 25。
    返回 (model, rows)。
    """
    parsed = parse_device_model_v2(yaml_load(_PV_TEMP_YAML), file="pv_temp_derating.yaml")
    assert parsed.ok and parsed.document is not None, parsed.diagnostics
    pv_doc = parsed.document
    built = build_math_contribution(pv_doc)
    assert built.ok, built.diagnostics
    contribution = built.contribution
    doc = {
        "schema": "ies.assembly",
        "schema_version": "1.0.0",
        "assembly": {"id": "pv-temp", "name": "PV 温度口径"},
        "project_baseline": {
            "resolution": "1h", "start_year": 2025, "operation_years": 1, "scenario_mode": "single",
        },
        "devices": {
            "pv1": {
                "definition": {"id": "acme.device.pv_temp_derating"},
                "asset_origin": "new",
                "properties": {
                    "rated_capacity_kwp": {"value": 50, "unit": "kWp"},
                },
                "predefined_interfaces": {
                    "solar_irradiance": {"mode": "constant", "value": 1000},
                    "ambient_temperature": {"mode": "constant", "value": 25},
                },
                "economics": {},
            },
        },
        "connections": {},
        "planning": {
            "objective": {"sense": "minimize", "expression": "pv_cap"},
            "variables": {
                "pv_cap": {
                    "device_ref": "pv1",
                    "parameter": "rated_capacity_kwp",
                    "lower_bound": "0",
                    "upper_bound": "50",
                    "unit": "kWp",
                },
            },
            "constraints": {},
        },
        "outputs": {"series": []},
    }
    doc = inline_assembly_doc(doc, {"acme.device.pv_temp_derating": pv_doc})
    artifact = ValidatedAssemblyArtifact(
        canonical_text=json.dumps(doc), receipt=ValidationReceipt(),
    )
    models = {"pv1": contribution}
    finance = merge_effective(FinanceProfile.from_dict(_finance_payload()), None)
    materialized = materialize_non_predictive_series(
        artifact, {}, operation_years=1,
    )
    config = CalculationConfig(
        mode="planning",
        generator="ies.generator.highs_milp@1.4.1",
        solver="ies.solver.highs@1.16.1",
        precision="medium",
        time_limit_seconds=600,
        outputs=["solution"],
    )
    model, _, _ = build_project_model(artifact, models, materialized, finance, config, _evaluation_n(1))
    return model, {row.name: row for row in model.constraints}


def test_pv_generation_at_reference_temperature_has_no_derating() -> None:
    """25°C 标准辐照下 PV 无温度折减（发电＝额定×辐照比）。

    目录方程的 `(ambient_temperature[t] - 25)` 按接口声明单位 °C
    书写；旧实现把环境序列换算为 K 后相减（298.15−25），温度项
    得约 −1.09，发电恒为负/零，本测试在旧代码上为红。
    """
    _, rows = _pv_25c_inputs()
    row = rows["pv1__pv_generation__t0"]
    assert (row.sense, row.rhs) == ("eq", 0.0)
    coeffs = _coeffs(row.expression)
    assert coeffs["pv1__electric_out__t0"] == pytest.approx(1.0)
    # 额定被建设变量接管：建设变量系数＝−辐照比×温度因子；
    # 25°C 时温度因子应为 1（1 − 0.004×0），与额定/辐照无关。
    assert coeffs["pv_cap"] == pytest.approx(-1.0)
    assert row.expression.constant == pytest.approx(0.0)


def test_sale_tariff_sign_flips() -> None:
    """售电方向记账为负（与购电对称）。

    必须引用与方向一致的 sale 后缀；反向 purchase 后缀引用售电绑定
    与装配闸门同理非法（见 direction_suffix_mismatch）。
    """
    artifact, models, materialized, finance, config, evaluation = _inputs(
        tariff_direction="sale",
        objective="tank1__maintenance + load1__heat_in__energy_sale",
    )
    model, _, _ = build_project_model(artifact, models, materialized, finance, config, evaluation)
    coeffs = _coeffs(model.objective)
    assert coeffs["load1__heat_in__t0"] == pytest.approx(-0.0007, rel=1e-9)
    # 反向后缀不在符号表内，编译边界即大声拒绝（装配侧以
    # direction_suffix_mismatch 精确阻断，此处不断言具体子类）。
    with pytest.raises(ExpressionError):
        artifact2, models2, materialized2, finance2, config2, _ = _inputs(
            tariff_direction="sale",
            objective="tank1__maintenance + load1__heat_in__energy_purchase",
        )
        build_project_model(artifact2, models2, materialized2, finance2, config2, evaluation)


def test_time_series_tariff_pointwise_purchase() -> None:
    """时变购电逐点计价：每步系数 = +price[t]/1000（1h 步长）。

    正价折入、零价该步无项、负价按财务契约自然通过（分量为负，
    不是钳零；见 finance.md/finance-yaml 计价规则）。
    """
    artifact, models, materialized, finance, config, evaluation = _priced_inputs(
        "purchase",
        (0.5, 0.0, -0.25),
        "tank1__maintenance + load1__heat_in__energy_purchase",
    )
    model, _, _ = build_project_model(artifact, models, materialized, finance, config, evaluation)
    coeffs = _coeffs(model.objective)
    assert coeffs["load1__heat_in__t0"] == pytest.approx(0.0005, rel=1e-9)
    assert "load1__heat_in__t1" not in coeffs
    assert coeffs["load1__heat_in__t2"] == pytest.approx(-0.00025, rel=1e-9)
    assert coeffs["load1__heat_in__t3"] == pytest.approx(0.0005, rel=1e-9)


def test_time_series_tariff_pointwise_sale() -> None:
    """时变售电逐点计价：每步系数 = −price[t]/1000；负价反转为正分量。"""
    artifact, models, materialized, finance, config, evaluation = _priced_inputs(
        "sale",
        (0.5, 0.0, -0.25),
        "tank1__maintenance + load1__heat_in__energy_sale",
    )
    model, _, _ = build_project_model(artifact, models, materialized, finance, config, evaluation)
    coeffs = _coeffs(model.objective)
    assert coeffs["load1__heat_in__t0"] == pytest.approx(-0.0005, rel=1e-9)
    assert "load1__heat_in__t1" not in coeffs
    assert coeffs["load1__heat_in__t2"] == pytest.approx(0.00025, rel=1e-9)


def test_bilinear_unsupported() -> None:
    artifact, models, materialized, finance, config, evaluation = _inputs(bilinear=True)
    with pytest.raises(LoweringUnsupportedError):
        build_project_model(artifact, models, materialized, finance, config, evaluation)


def test_model_rejects_bad_sense() -> None:
    with pytest.raises(ValueError, match="目标方向"):
        LinearModel(sense="sideways")


def test_mps_tiny_maximize_model_exact_text() -> None:
    model = LinearModel(
        variables=(
            LinearVariable(name="x", lower=0.0, upper=10.0),
            LinearVariable(name="b", lower=0.0, upper=1.0, kind="binary"),
            LinearVariable(name="free", lower=None, upper=None),
        ),
        constraints=(
            LinearConstraint(
                name="cap",
                expression=LinearExpression(
                    terms=((("x", 0), 2.0), (("b", 0), 5.0)),
                    constant=-1.0,
                ),
                sense="le",
                rhs=4.0,
            ),
        ),
        objective=LinearExpression(
            terms=((("x", 0), 1.0), (("b", 0), -3.0)), constant=7.0,
        ),
        sense="maximize",
    )
    text, offset = write_mps(model)
    assert offset == 7.0
    assert text == (
        "NAME          IES_MILP\n"
        "ROWS\n"
        " N  OBJ\n"
        " L  cap\n"
        "COLUMNS\n"
        "    b  OBJ  -3.0  cap  5.0\n"
        "    free  OBJ  0.0\n"
        "    x  OBJ  1.0  cap  2.0\n"
        "RHS\n"
        "    RHS1  cap  5.0\n"
        "BOUNDS\n"
        " BV       BND1  b\n"
        " FR       BND1  free\n"
        " LO       BND1  x  0.0\n"
        " UP       BND1  x  10.0\n"
        "OBJSENSE\n"
        " MAX\n"
        "ENDATA\n"
    )


def test_finance_component_declarations_cover_produced_idents() -> None:
    """分量声明覆盖全部已声明产出分量，与目标写法无关。

    mini 夹具（购电绑定）：tank1(new) 未声明 construction → 不声明、不补零；
    maintenance 声明聚合项及明细项（单位 CNY，口径 period）；计费端口只声明
    与方向一致的 energy_purchase 后缀，反向 sale 后缀不存在。
    """
    artifact, models, materialized, finance, _config, _ = _inputs()
    decls = finance_component_declarations(artifact, models, materialized, finance, _evaluation_n(1))
    assert set(decls) == {
        "tank1__maintenance",
        "tank1__maintenance__annual_om",
        "tank1__maintenance__var_om",
        "load1__heat_in__energy_purchase",
    }
    annual = decls["tank1__maintenance__annual_om"]
    assert annual["unit"] == "CNY"
    assert annual["caliber"] == "period"
    assert annual["terms"] == {"tank_cap": pytest.approx(0.035)}
    assert annual["constant"] == pytest.approx(0.0)
    variable = decls["tank1__maintenance__var_om"]
    assert variable["unit"] == "CNY"
    assert variable["caliber"] == "period"
    assert variable["constant"] == pytest.approx(438.0)
    total_maint = decls["tank1__maintenance"]
    assert total_maint["unit"] == "CNY"
    assert total_maint["caliber"] == "period"
    assert total_maint["terms"] == {"tank_cap": pytest.approx(0.035)}
    assert total_maint["constant"] == pytest.approx(438.0)
    purchase = decls["load1__heat_in__energy_purchase"]
    assert purchase["unit"] == "CNY"
    assert purchase["caliber"] == "period"


def test_finance_component_sale_binding_declares_sale_only() -> None:
    """售电绑定只声明 sale 后缀：已带负号记账，不与 purchase 双计。

    mini 夹具把 load1.heat_in 方向改为 sale：load1.heat_in 走 LP 逐时
    变量，8760 项系数均为 −0.7/3.6e6×3600 = −0.0007（与目标系数的
    test_sale_tariff_sign_flips 同源），sale 分量自身为负。
    """
    artifact, models, materialized, finance, _config, _ = _inputs(
        tariff_direction="sale", objective="load1__heat_in__energy_sale",
    )
    decls = finance_component_declarations(artifact, models, materialized, finance, _evaluation_n(1))
    assert set(decls) == {
        "tank1__maintenance",
        "tank1__maintenance__annual_om",
        "tank1__maintenance__var_om",
        "load1__heat_in__energy_sale",
    }
    sale = decls["load1__heat_in__energy_sale"]
    assert sale["unit"] == "CNY"
    assert sale["caliber"] == "period"
    assert sale["constant"] == pytest.approx(0.0)
    assert len(sale["terms"]) == 8760
    assert set(sale["terms"]) == {f"load1__heat_in__t{t}" for t in range(8760)}
    for coeff in sale["terms"].values():
        assert coeff == pytest.approx(-0.0007, rel=1e-9)
