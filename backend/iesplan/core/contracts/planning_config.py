"""无状态纯数据类型: 规划配置 PlanningConfig(宪法 4.6 / 0.6.5 条目 1-2)。

规划配置只描述规划问题: 目标函数/目标权重、规划变量、容量上下界和规划/系统
约束。它不保存财务参数(财务参数由 FinanceProfile/FinanceOverrides 确定性合并
生成的不可变 EffectiveFinanceConfig 承载, finance-yaml@1.0.0)或
generator/solver 选项(属于计算配置)。

- 规划与结果财务计算必须固定同一不可变 EffectiveFinanceConfig
  (由项目当前有效财务快照指针保证, 不做内容摘要);
- 目标函数可以引用模型技术量、有效快照财务分量、规划变量和约束;
- 约束为命名映射, 表达式使用受限声明式语法(语法本体属 modeling/装配域,
  本契约只做形状与白名单校验);
- 深度不可变: 嵌套容器构造时递归冻结。

本模块只依赖标准库与 ``core.diagnostics``, 不导入任何业务模块
(core/contracts 边界, 宪法 4.1)。
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation, Overflow, localcontext
from types import MappingProxyType
from typing import Any, Final

from iesplan.core.diagnostics import Diagnostic, make_diag

#: 目标方向。
OBJECTIVE_SENSES: Final[tuple[str, ...]] = ("minimize", "maximize")

#: 约束种类白名单（标量关系 / 逐时步关系 / 财务金额关系 / 分期物理关系）。
CONSTRAINT_TYPES: Final[tuple[str, ...]] = (
    "scalar_relation",
    "step_relation",
    "amount_relation",
    "period_relation",
)

#: 分期物理关系可选作用域（省略为全运营期单条标量）。
PERIOD_CONSTRAINT_SCOPES: Final[tuple[str, ...]] = (
    "each_operation_year",
    "each_tax_month",
)

#: 分期物理关系引用类型白名单。
PERIOD_REFERENCE_KINDS: Final[tuple[str, ...]] = (
    "device_flow",
    "device_variable",
    "system_quantity",
    "device_property",
)

#: 分期物理关系聚合/采样算子白名单。
PERIOD_AGGREGATIONS: Final[tuple[str, ...]] = (
    "integrate",
    "sum",
    "initial",
    "end",
)

#: 表达式最大长度(受限声明式语法, 防病态输入)。
EXPRESSION_MAX_LENGTH: Final[int] = 4096

#: 校验诊断码(登记于 core.diagnostics.NEW_DIAG_CODES)。
PLANNING_CONFIG_INVALID = "PROJ-PLAN-001"

class PlanningConfigError(ValueError):
    """PlanningConfig 校验失败(非法字段/类型/范围/未知键)。"""

    def __init__(
        self,
        message: str,
        *,
        message_key: str | None = None,
        params: Mapping[str, object] | None = None,
        field_path: str | None = None,
    ) -> None:
        super().__init__(message)
        self.message_key = message_key
        self.params: dict[str, object] = dict(params) if params is not None else {}
        self.field_path = field_path

def _to_decimal(value: object, field_name: str) -> Decimal:
    """字段 → Decimal(与 finance_config 同规: 拒 float/bool/NaN/Infinity)。"""
    if isinstance(value, bool) or value is None:
        raise PlanningConfigError(f"{field_name}: 必须是十进制数值")
    try:
        if isinstance(value, Decimal):
            d = value
        elif isinstance(value, int):
            d = Decimal(value)
        elif isinstance(value, str):
            d = Decimal(value)
        else:
            raise PlanningConfigError(f"{field_name}: 类型 {type(value).__name__} 不受支持")
        if not d.is_finite():
            raise PlanningConfigError(f"{field_name}: 禁止 NaN/Infinity")
    except (InvalidOperation, Overflow) as exc:
        raise PlanningConfigError(f"{field_name}: 十进制解析失败") from exc
    return d

def _decimal_to_canonical(d: Decimal) -> str:
    """Decimal → 定点十进制字符串(规范化字典输出)。"""
    with localcontext() as ctx:
        ctx.prec = 30
        return format(d, "f")

# ---------------------------------------------------------------------------
# 子结构
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class Objective:
    """目标函数(规划配置唯一目标; 表达式引用模型技术量与财务公共参数)。

    属性:
        sense: 'minimize' | 'maximize'。
        expression: 受限声明式表达式(语法本体属 modeling/装配域)。
    """

    sense: str
    expression: str

    def __post_init__(self) -> None:
        if self.sense not in OBJECTIVE_SENSES:
            raise PlanningConfigError(
                f"非法目标方向: {self.sense!r}, 允许值 {OBJECTIVE_SENSES}",
                message_key="ies.diag.planning.invalid_objective_sense",
                params={
                    "field": "objective.sense",
                    "allowed": ", ".join(OBJECTIVE_SENSES),
                    "actual": repr(self.sense),
                },
                field_path="objective.sense",
            )
        if not isinstance(self.expression, str) or not self.expression.strip():
            raise PlanningConfigError(
                "目标表达式必须为非空字符串",
                message_key="ies.diag.planning.empty_objective_expression",
                field_path="objective.expression",
            )
        if len(self.expression) > EXPRESSION_MAX_LENGTH:
            raise PlanningConfigError(
                f"目标表达式超出长度上限 {EXPRESSION_MAX_LENGTH}"
            )

    def to_dict(self) -> dict:
        return {"sense": self.sense, "expression": self.expression}

    @classmethod
    def from_dict(cls, mapping: object) -> Objective:
        if not isinstance(mapping, Mapping):
            raise PlanningConfigError("objective 必须是字典")
        unknown = set(mapping) - {"sense", "expression"}
        if unknown:
            raise PlanningConfigError(f"objective 存在未知字段: {sorted(unknown)}")
        missing = {"sense", "expression"} - set(mapping)
        if missing:
            raise PlanningConfigError(f"objective 缺少字段: {sorted(missing)}")
        return cls(sense=str(mapping["sense"]), expression=str(mapping["expression"]))

@dataclass(frozen=True, slots=True)
class PlanningVariable:
    """规划变量(首年建设容量优化变量; 上下界即容量边界)。

    属性:
        device_ref: 绑定的设备实例引用(如 'heat_pump_1'; 装配域校验存在性)。
        parameter: 变量对应的设备技术参数名。
        lower_bound / upper_bound: 容量上下界(Decimal; None=无界)。
            下界是无条件容量下界(缺席语义为 0 由生成器落实), 不得重定义
            为建设触发阈值。同实例同参数唯一性由用户输入边界核对,
            不在本值对象重复实现。
        unit: 变量单位(可空; 声明时须与设备参数一致)。

    破坏性说明(assembly 3.0.0 未发布期间): 本契约不再接受 ``year_offset``
    (出现即未知字段阻断, 无兼容分支); 同一实例同一参数只允许一个变量。
    """

    device_ref: str
    parameter: str
    lower_bound: Decimal | None = None
    upper_bound: Decimal | None = None
    unit: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.device_ref, str) or not self.device_ref.strip():
            raise PlanningConfigError("规划变量 device_ref 必须为非空字符串")
        if not isinstance(self.parameter, str) or not self.parameter.strip():
            raise PlanningConfigError("规划变量 parameter 必须为非空字符串")
        # 建设容量非负：显式负界无意义；未填下界的模型语义下界为 0
        #（生成器侧落实，本契约只保留 None）。
        if self.lower_bound is not None and self.lower_bound < 0:
            raise PlanningConfigError(
                f"规划变量 lower_bound 不可为负, 实际 {self.lower_bound}"
            )
        if self.upper_bound is not None and self.upper_bound < 0:
            raise PlanningConfigError(
                f"规划变量 upper_bound 不可为负, 实际 {self.upper_bound}"
            )
        if self.lower_bound is not None and self.upper_bound is not None:
            if self.lower_bound > self.upper_bound:
                raise PlanningConfigError(
                    f"规划变量上下界颠倒: lower={self.lower_bound} > upper={self.upper_bound}",
                    message_key="ies.diag.planning.invalid_bounds",
                    params={
                        "lower": str(self.lower_bound),
                        "upper": str(self.upper_bound),
                    },
                )
        if self.unit is not None and (not isinstance(self.unit, str) or not self.unit):
            raise PlanningConfigError("规划变量 unit 必须为非空字符串")

    def to_dict(self) -> dict:
        res: dict[str, Any] = {
            "device_ref": self.device_ref,
            "parameter": self.parameter,
            "lower_bound": (
                _decimal_to_canonical(self.lower_bound)
                if self.lower_bound is not None
                else None
            ),
            "upper_bound": (
                _decimal_to_canonical(self.upper_bound)
                if self.upper_bound is not None
                else None
            ),
            "unit": self.unit,
        }
        return res

    @classmethod
    def from_dict(cls, mapping: object) -> PlanningVariable:
        if not isinstance(mapping, Mapping):
            raise PlanningConfigError("规划变量必须是字典")
        unknown = set(mapping) - {
            "device_ref", "parameter",
            "lower_bound", "upper_bound", "unit",
        }
        if unknown:
            raise PlanningConfigError(f"规划变量存在未知字段: {sorted(unknown)}")
        missing = {"device_ref", "parameter"} - set(mapping)
        if missing:
            raise PlanningConfigError(f"规划变量缺少字段: {sorted(missing)}")
        lower = mapping.get("lower_bound")
        upper = mapping.get("upper_bound")
        return cls(
            device_ref=str(mapping["device_ref"]),
            parameter=str(mapping["parameter"]),
            lower_bound=(
                _to_decimal(lower, "lower_bound") if lower is not None else None
            ),
            upper_bound=(
                _to_decimal(upper, "upper_bound") if upper is not None else None
            ),
            unit=(
                str(mapping["unit"])
                if mapping.get("unit") is not None
                else None
            ),
        )

@dataclass(frozen=True, slots=True)
class Constraint:
    """规划/系统约束(命名映射中的一项)。

    属性:
        type: 约束种类白名单(scalar_relation/step_relation/amount_relation/period_relation)。
        expression: 受限声明式表达式。
        enabled: 是否启用(False=保留但不参与规划)。
        references: 局部别名引用映射（step_relation/amount_relation/period_relation）。
        scope: 分期作用域（仅 period_relation 可选：each_operation_year / each_tax_month；None=全运营期）。
    """

    type: str
    expression: str
    enabled: bool = True
    references: Mapping[str, Mapping[str, object]] | None = None
    scope: str | None = None

    def __post_init__(self) -> None:
        if self.type not in CONSTRAINT_TYPES:
            raise PlanningConfigError(
                f"非法约束种类: {self.type!r}, 允许值 {CONSTRAINT_TYPES}",
                message_key="ies.diag.planning.invalid_constraint_type",
                params={
                    "field": "constraints.type",
                    "allowed": ", ".join(CONSTRAINT_TYPES),
                    "actual": repr(self.type),
                },
                field_path="constraints.type",
            )
        if not isinstance(self.expression, str) or not self.expression.strip():
            raise PlanningConfigError("约束表达式必须为非空字符串")
        if len(self.expression) > EXPRESSION_MAX_LENGTH:
            raise PlanningConfigError(f"约束表达式超出长度上限 {EXPRESSION_MAX_LENGTH}")
        if not isinstance(self.enabled, bool):
            raise PlanningConfigError(
                f"enabled 必须为布尔值, 实际 {type(self.enabled).__name__}"
            )
        if self.type != "period_relation" and self.scope is not None:
            raise PlanningConfigError("只有 period_relation 约束允许 scope")

        if self.type == "step_relation":
            if not isinstance(self.references, Mapping) or not self.references:
                raise PlanningConfigError("step_relation.references 必须为非空映射")
            refs = {}
            for alias, target in sorted(self.references.items(), key=lambda item: str(item[0])):
                if not isinstance(alias, str) or re.fullmatch(r"[a-z][a-z0-9_]*", alias) is None:
                    raise PlanningConfigError(f"非法局部别名: {alias!r}")
                if not isinstance(target, Mapping) or set(target) != {"instance", "interface"}:
                    raise PlanningConfigError(f"引用 {alias!r} 只允许 instance/interface 两个字段")
                if any(
                    not isinstance(target[key], str) or not target[key]
                    for key in ("instance", "interface")
                ):
                    raise PlanningConfigError(f"引用 {alias!r} 必须明确实例与真实端口")
                refs[alias] = MappingProxyType(dict(target))
            object.__setattr__(self, "references", MappingProxyType(refs))
        elif self.type == "amount_relation":
            if not isinstance(self.references, Mapping) or not self.references:
                raise PlanningConfigError("amount_relation.references 必须为非空映射")
            refs = {}
            for alias, target in sorted(self.references.items(), key=lambda item: str(item[0])):
                if not isinstance(alias, str) or re.fullmatch(r"[a-z][a-z0-9_]*", alias) is None:
                    raise PlanningConfigError(f"非法局部别名: {alias!r}")
                if not isinstance(target, Mapping) or set(target) != {"kind", "id", "period"}:
                    raise PlanningConfigError(f"引用 {alias!r} 只允许 kind/id/period 三个字段")
                if target["kind"] not in ("amount", "baseline"):
                    raise PlanningConfigError(f"引用 {alias!r} kind 必须为 amount 或 baseline")
                if not isinstance(target["id"], str) or not target["id"]:
                    raise PlanningConfigError(f"引用 {alias!r} 必须明确 id")
                period = _amount_constraint_period(
                    target["period"], alias, baseline=target["kind"] == "baseline",
                )
                refs[alias] = MappingProxyType({**target, "period": MappingProxyType(period)})
            object.__setattr__(self, "references", MappingProxyType(refs))
        elif self.type == "period_relation":
            if self.scope is not None and self.scope not in PERIOD_CONSTRAINT_SCOPES:
                raise PlanningConfigError(
                    f"period_relation.scope 非法: {self.scope!r}, 允许值 {PERIOD_CONSTRAINT_SCOPES}"
                )
            if not isinstance(self.references, Mapping) or not self.references:
                raise PlanningConfigError("period_relation.references 必须为非空映射")
            refs = {}
            for alias, target in sorted(self.references.items(), key=lambda item: str(item[0])):
                if not isinstance(alias, str) or re.fullmatch(r"[a-z][a-z0-9_]*", alias) is None:
                    raise PlanningConfigError(f"非法局部别名: {alias!r}")
                refs[alias] = _freeze_mapping(_period_constraint_reference(target, alias))
            object.__setattr__(self, "references", MappingProxyType(refs))
        elif self.references is not None:
            raise PlanningConfigError(
                "只有 step_relation/amount_relation/period_relation 约束允许 references"
            )

    def to_dict(self) -> dict:
        value: dict[str, Any] = {
            "type": self.type,
            "expression": self.expression,
            "enabled": self.enabled,
        }
        if self.type == "period_relation" and self.scope is not None:
            value["scope"] = self.scope
        if self.type in ("step_relation", "amount_relation", "period_relation"):
            assert self.references is not None
            value["references"] = {
                alias: _thaw_mapping(ref)
                for alias, ref in self.references.items()
            }
        return value

    @classmethod
    def from_dict(cls, mapping: object) -> Constraint:
        if not isinstance(mapping, Mapping):
            raise PlanningConfigError("约束必须是字典")
        unknown = set(mapping) - {"type", "expression", "enabled", "references", "scope"}
        if unknown:
            raise PlanningConfigError(f"约束存在未知字段: {sorted(unknown)}")
        missing = {"type", "expression"} - set(mapping)
        if missing:
            raise PlanningConfigError(f"约束缺少字段: {sorted(missing)}")
        enabled = mapping.get("enabled", True)
        if not isinstance(enabled, bool):
            raise PlanningConfigError(
                f"enabled 必须为布尔值, 实际 {type(enabled).__name__}"
            )
        raw_scope = mapping.get("scope")
        if raw_scope is not None and not isinstance(raw_scope, str):
            raise PlanningConfigError(f"scope 必须为字符串或 null, 实际 {type(raw_scope).__name__}")
        return cls(
            type=str(mapping["type"]),
            expression=str(mapping["expression"]),
            enabled=enabled,
            references=mapping.get("references"),
            scope=raw_scope,
        )


def _freeze_mapping(value: object) -> Any:
    if isinstance(value, Mapping):
        return MappingProxyType({str(k): _freeze_mapping(v) for k, v in value.items()})
    return value


def _thaw_mapping(value: object) -> Any:
    if isinstance(value, Mapping):
        return {str(k): _thaw_mapping(v) for k, v in value.items()}
    return value


def _period_constraint_factor(value: object, alias: str) -> dict[str, Any]:
    """Validate optional weighting factor on a period_relation reference."""
    if not isinstance(value, Mapping):
        raise PlanningConfigError(f"引用 {alias!r} factor 必须为映射")
    kind = value.get("kind")
    if kind == "constant":
        if set(value) != {"kind", "value", "unit"}:
            raise PlanningConfigError(f"引用 {alias!r} constant factor 只允许 kind/value/unit 三个字段")
        raw_val = value["value"]
        if isinstance(raw_val, bool) or raw_val is None:
            raise PlanningConfigError(f"引用 {alias!r} factor.value 必须为有限数值")
        if isinstance(raw_val, (int, float)):
            fval = float(raw_val)
        elif isinstance(raw_val, (Decimal, str)):
            try:
                fval = float(Decimal(str(raw_val)))
            except (InvalidOperation, Overflow, ValueError) as exc:
                raise PlanningConfigError(f"引用 {alias!r} factor.value 数值解析失败") from exc
        else:
            raise PlanningConfigError(f"引用 {alias!r} factor.value 类型不受支持")
        import math

        if not math.isfinite(fval):
            raise PlanningConfigError(f"引用 {alias!r} factor.value 禁止 NaN/Infinity")
        unit = value["unit"]
        if not isinstance(unit, str) or not unit.strip():
            raise PlanningConfigError(f"引用 {alias!r} factor.unit 必须为非空字符串")
        return {"kind": "constant", "value": fval, "unit": unit.strip()}
    if kind == "data_full":
        allowed = {"kind", "dataset_id", "path", "column", "unit", "content", "series_meta"}
        unknown = set(value) - allowed
        if unknown:
            raise PlanningConfigError(f"引用 {alias!r} data_full factor 存在未知字段: {sorted(unknown)}")
        has_ds = value.get("dataset_id") is not None
        has_path = value.get("path") is not None
        if not has_ds and not has_path:
            raise PlanningConfigError(f"引用 {alias!r} data_full factor 必须提供 dataset_id 或 path")
        out: dict[str, Any] = {"kind": "data_full"}
        if has_ds:
            ds_id = value["dataset_id"]
            if isinstance(ds_id, bool) or not isinstance(ds_id, int) or ds_id < 1:
                raise PlanningConfigError(f"引用 {alias!r} factor.dataset_id 必须为正整数")
            out["dataset_id"] = ds_id
            col = value.get("column")
            if not isinstance(col, str) or not col.strip():
                raise PlanningConfigError(f"引用 {alias!r} 指定 dataset_id 时必须提供非空 column")
            out["column"] = col.strip()
        if has_path:
            path = value["path"]
            if not isinstance(path, str) or not path.strip():
                raise PlanningConfigError(f"引用 {alias!r} factor.path 必须为非空字符串")
            out["path"] = path.strip()
            if "column" in value and value["column"] is not None:
                col = value["column"]
                if not isinstance(col, str) or not col.strip():
                    raise PlanningConfigError(f"引用 {alias!r} factor.column 必须为非空字符串")
                out["column"] = col.strip()
        if "unit" in value and value["unit"] is not None:
            unit = value["unit"]
            if not isinstance(unit, str) or not unit.strip():
                raise PlanningConfigError(f"引用 {alias!r} factor.unit 必须为非空字符串")
            out["unit"] = unit.strip()
        if "content" in value and value["content"] is not None:
            content = value["content"]
            if not isinstance(content, Mapping) or set(content) != {"object_id", "media_type"}:
                raise PlanningConfigError(f"引用 {alias!r} factor.content 只允许 object_id/media_type")
            if any(not isinstance(content[k], str) or not content[k] for k in ("object_id", "media_type")):
                raise PlanningConfigError(f"引用 {alias!r} factor.content 字段须为非空字符串")
            out["content"] = {"object_id": content["object_id"], "media_type": content["media_type"]}
        if "series_meta" in value and value["series_meta"] is not None:
            sm = value["series_meta"]
            if not isinstance(sm, Mapping) or set(sm) != {"resolution", "point_count", "unit"}:
                raise PlanningConfigError(
                    f"引用 {alias!r} factor.series_meta 只允许 resolution/point_count/unit"
                )
            if not isinstance(sm["resolution"], str) or not sm["resolution"]:
                raise PlanningConfigError(f"引用 {alias!r} factor.series_meta.resolution 非法")
            pc = sm["point_count"]
            if isinstance(pc, bool) or not isinstance(pc, int) or pc < 1:
                raise PlanningConfigError(f"引用 {alias!r} factor.series_meta.point_count 须为正整数")
            if not isinstance(sm["unit"], str) or not sm["unit"].strip():
                raise PlanningConfigError(f"引用 {alias!r} factor.series_meta.unit 须为非空字符串")
            out["series_meta"] = {
                "resolution": sm["resolution"],
                "point_count": pc,
                "unit": sm["unit"].strip(),
            }
        return out
    raise PlanningConfigError(f"引用 {alias!r} factor.kind 必须为 constant 或 data_full")


def _period_constraint_reference(target: object, alias: str) -> dict[str, Any]:
    """Validate one reference entry of a period_relation constraint."""
    if not isinstance(target, Mapping):
        raise PlanningConfigError(f"引用 {alias!r} 必须为映射")
    kind = target.get("kind")
    if not isinstance(kind, str) or kind not in PERIOD_REFERENCE_KINDS:
        raise PlanningConfigError(
            f"引用 {alias!r} kind 非法: {kind!r}, 允许值 {PERIOD_REFERENCE_KINDS}"
        )
    if kind == "device_flow":
        allowed = {"kind", "instance", "interface", "aggregation", "factor"}
        unknown = set(target) - allowed
        if unknown:
            raise PlanningConfigError(f"引用 {alias!r} 存在未知字段: {sorted(unknown)}")
        for key in ("instance", "interface"):
            if not isinstance(target.get(key), str) or not str(target[key]).strip():
                raise PlanningConfigError(f"引用 {alias!r} 必须明确非空 {key}")
        out: dict[str, Any] = {
            "kind": "device_flow",
            "instance": str(target["instance"]),
            "interface": str(target["interface"]),
        }
        agg = target.get("aggregation")
        if agg is not None:
            if agg not in ("integrate", "sum"):
                raise PlanningConfigError(f"引用 {alias!r} device_flow.aggregation 必须为 integrate 或 sum")
            out["aggregation"] = agg
        if target.get("factor") is not None:
            out["factor"] = _period_constraint_factor(target["factor"], alias)
        return out

    if kind == "device_variable":
        allowed = {"kind", "instance", "variable", "aggregation", "factor"}
        unknown = set(target) - allowed
        if unknown:
            raise PlanningConfigError(f"引用 {alias!r} 存在未知字段: {sorted(unknown)}")
        for key in ("instance", "variable"):
            if not isinstance(target.get(key), str) or not str(target[key]).strip():
                raise PlanningConfigError(f"引用 {alias!r} 必须明确非空 {key}")
        agg = target.get("aggregation")
        if not isinstance(agg, str) or agg not in PERIOD_AGGREGATIONS:
            raise PlanningConfigError(
                f"引用 {alias!r} device_variable.aggregation 必须为 {PERIOD_AGGREGATIONS}"
            )
        out = {
            "kind": "device_variable",
            "instance": str(target["instance"]),
            "variable": str(target["variable"]),
            "aggregation": agg,
        }
        if target.get("factor") is not None:
            if agg not in ("integrate", "sum"):
                raise PlanningConfigError(
                    f"引用 {alias!r} 仅 integrate/sum 聚合支持 factor，{agg!r} 不支持"
                )
            out["factor"] = _period_constraint_factor(target["factor"], alias)
        return out

    if kind == "system_quantity":
        allowed = {"kind", "block", "variable", "aggregation", "factor"}
        unknown = set(target) - allowed
        if unknown:
            raise PlanningConfigError(f"引用 {alias!r} 存在未知字段: {sorted(unknown)}")
        for key in ("block", "variable"):
            if not isinstance(target.get(key), str) or not str(target[key]).strip():
                raise PlanningConfigError(f"引用 {alias!r} 必须明确非空 {key}")
        agg = target.get("aggregation")
        if not isinstance(agg, str) or agg not in PERIOD_AGGREGATIONS:
            raise PlanningConfigError(
                f"引用 {alias!r} system_quantity.aggregation 必须为 {PERIOD_AGGREGATIONS}"
            )
        out = {
            "kind": "system_quantity",
            "block": str(target["block"]),
            "variable": str(target["variable"]),
            "aggregation": agg,
        }
        if target.get("factor") is not None:
            if agg not in ("integrate", "sum"):
                raise PlanningConfigError(
                    f"引用 {alias!r} 仅 integrate/sum 聚合支持 factor，{agg!r} 不支持"
                )
            out["factor"] = _period_constraint_factor(target["factor"], alias)
        return out

    # device_property
    if set(target) != {"kind", "instance", "property"}:
        raise PlanningConfigError(f"引用 {alias!r} device_property 只允许 kind/instance/property 三个字段")
    for key in ("instance", "property"):
        if not isinstance(target.get(key), str) or not str(target[key]).strip():
            raise PlanningConfigError(f"引用 {alias!r} 必须明确非空 {key}")
    return {
        "kind": "device_property",
        "instance": str(target["instance"]),
        "property": str(target["property"]),
    }


def _amount_constraint_period(value: object, alias: str, *, baseline: bool) -> dict:
    """The scalar constraint's fixed-period structural subset, not finance binding."""
    if not isinstance(value, Mapping):
        raise PlanningConfigError(f"引用 {alias!r} period 必须为映射")
    kind = value.get("kind")
    keys = {
        "scalar": {"kind"},
        "financial_year": {"kind", "year"},
        "tax_month": {"kind", "month"},
        "year_months": {"kind", "year"},
        "range": {"kind", "axis", "first", "last"},
    }
    if not isinstance(kind, str) or kind not in keys or set(value) != keys[kind]:
        raise PlanningConfigError(f"引用 {alias!r} period 必须明确固定期间，不允许 current 或未知字段")
    for name in set(value) - {"kind", "axis"}:
        number = value[name]
        if isinstance(number, bool) or not isinstance(number, int) or number < 1:
            if not (
                baseline and kind == "financial_year" and name == "year"
                and type(number) is int and number == 0
            ):
                raise PlanningConfigError(f"引用 {alias!r} period.{name} 必须为明确正整数")
    if kind == "range":
        if value["axis"] not in ("financial_year", "tax_month") or value["first"] > value["last"]:
            raise PlanningConfigError(f"引用 {alias!r} range 轴或上下界非法")
    return dict(value)

@dataclass(frozen=True, slots=True)
class ConstructionScale:
    """Activity-only interval in the planning variable's business unit."""

    active_lower_bound: Decimal = Decimal("0")
    active_upper_bound: Decimal | None = None

    def __post_init__(self) -> None:
        if self.active_lower_bound < 0:
            raise PlanningConfigError("active_lower_bound 必须非负")
        if self.active_upper_bound is not None and (
            self.active_upper_bound < 0 or self.active_lower_bound > self.active_upper_bound
        ):
            raise PlanningConfigError("construction scale 活动上下界非法")

    def to_dict(self) -> dict:
        return {
            "active_lower_bound": _decimal_to_canonical(self.active_lower_bound),
            "active_upper_bound": (
                _decimal_to_canonical(self.active_upper_bound)
                if self.active_upper_bound is not None else None
            ),
        }

    @classmethod
    def from_dict(cls, mapping: object) -> ConstructionScale:
        if not isinstance(mapping, Mapping):
            raise PlanningConfigError("construction_units.scales 项必须为映射")
        unknown = set(mapping) - {"active_lower_bound", "active_upper_bound"}
        if unknown:
            raise PlanningConfigError(f"construction scale 未知字段: {sorted(unknown)}")
        lower = mapping.get("active_lower_bound", "0")
        upper = mapping.get("active_upper_bound")
        if not isinstance(lower, str) or (upper is not None and not isinstance(upper, str)):
            raise PlanningConfigError("活动规模界必须为十进制字符串或 null")
        return cls(
            _to_decimal(lower, "active_lower_bound"),
            _to_decimal(upper, "active_upper_bound") if upper is not None else None,
        )


@dataclass(frozen=True, slots=True)
class ConstructionUnit:
    """One new instance and its related planning scales."""

    device_ref: str
    mode: str
    scales: Mapping[str, ConstructionScale]

    def __post_init__(self) -> None:
        if not isinstance(self.device_ref, str) or not self.device_ref:
            raise PlanningConfigError("construction_unit.device_ref 必须为实例 ID")
        if self.mode not in ("mandatory", "optional", "excluded"):
            raise PlanningConfigError("construction_unit.mode 必须为 mandatory、optional 或 excluded")
        if not isinstance(self.scales, Mapping) or not self.scales:
            raise PlanningConfigError("construction_unit.scales 必须为非空映射")
        object.__setattr__(
            self, "scales", MappingProxyType(dict(sorted(self.scales.items())))
        )

    def to_dict(self) -> dict:
        return {
            "device_ref": self.device_ref,
            "mode": self.mode,
            "scales": {name: scale.to_dict() for name, scale in self.scales.items()},
        }

    @classmethod
    def from_dict(cls, mapping: object) -> ConstructionUnit:
        if not isinstance(mapping, Mapping) or set(mapping) != {"device_ref", "mode", "scales"}:
            raise PlanningConfigError("construction_unit 必须且仅含 device_ref/mode/scales")
        raw = mapping["scales"]
        if not isinstance(raw, Mapping):
            raise PlanningConfigError("construction_unit.scales 必须为映射")
        return cls(
            device_ref=mapping["device_ref"], mode=mapping["mode"],
            scales={str(k): ConstructionScale.from_dict(v) for k, v in raw.items()},
        )


# ---------------------------------------------------------------------------
# PlanningConfig
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class PlanningConfig:
    """规划配置(不可变)。

    属性:
        objective: 目标函数(sense + 受限声明式表达式)。
        variables: 规划变量命名映射(容量/建设决策候选 + 上下界)。
        constraints: 约束命名映射(规划/系统约束)。
    文本文件只校验字头与领域约束，不做内容摘要。
    """

    objective: Objective
    variables: Mapping[str, PlanningVariable]
    constraints: Mapping[str, Constraint]
    construction_units: Mapping[str, ConstructionUnit] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.variables:
            raise PlanningConfigError(
                "规划配置必须至少声明一个规划变量",
                message_key="ies.diag.planning.empty_variables",
                field_path="variables",
            )
        used_instances: set[str] = set()
        used_scales: set[str] = set()
        for unit_id, unit in self.construction_units.items():
            if not re.fullmatch(r"[a-z][a-z0-9_]*", unit_id) or "__" in unit_id:
                raise PlanningConfigError(f"construction_unit ID 非法: {unit_id!r}")
            if unit.device_ref in used_instances:
                raise PlanningConfigError(f"实例 {unit.device_ref!r} 重复绑定建设单元")
            used_instances.add(unit.device_ref)
            for name in unit.scales:
                if name not in self.variables or self.variables[name].device_ref != unit.device_ref:
                    raise PlanningConfigError(f"建设单元 {unit_id!r} 的规模 {name!r} 归属错误")
                if name in used_scales:
                    raise PlanningConfigError(f"规划变量 {name!r} 重复用于建设单元")
                used_scales.add(name)
        object.__setattr__(
            self, "construction_units",
            MappingProxyType(dict(sorted(self.construction_units.items()))),
        )
        # 深度不可变 + 稳定键序
        object.__setattr__(
            self, "variables",
            MappingProxyType(
                {
                    k: v
                    for k, v in sorted(self.variables.items(), key=lambda kv: kv[0])
                }
            ),
        )
        object.__setattr__(
            self, "constraints",
            MappingProxyType(
                {
                    k: v
                    for k, v in sorted(self.constraints.items(), key=lambda kv: kv[0])
                }
            ),
        )

    def to_dict(self) -> dict:
        return {
            "objective": self.objective.to_dict(),
            "variables": {
                k: v.to_dict() for k, v in sorted(self.variables.items())
            },
            "constraints": {
                k: v.to_dict() for k, v in sorted(self.constraints.items())
            },
            **({"construction_units": {
                k: v.to_dict() for k, v in self.construction_units.items()
            }} if self.construction_units else {}),
        }

    @classmethod
    def from_dict(cls, mapping: object) -> PlanningConfig:
        """严格恢复: 未知字段拒绝; 必需字段缺失拒绝; 枚举之外拒绝。"""
        if not isinstance(mapping, Mapping):
            raise PlanningConfigError(
                f"规划配置必须是字典, 实际 {type(mapping).__name__}"
            )
        unknown = set(mapping) - {
            "objective", "variables", "constraints", "construction_units",
        }
        if unknown:
            raise PlanningConfigError(f"规划配置存在未知字段: {sorted(unknown)}")
        missing = {"objective", "variables"} - set(mapping)
        if missing:
            raise PlanningConfigError(f"规划配置缺少必需字段: {sorted(missing)}")
        variables_raw = mapping["variables"]
        if not isinstance(variables_raw, Mapping):
            raise PlanningConfigError("variables 必须是字典")
        variables = {
            str(k): PlanningVariable.from_dict(v) for k, v in variables_raw.items()
        }
        constraints_raw = mapping.get("constraints", {})
        if not isinstance(constraints_raw, Mapping):
            raise PlanningConfigError("constraints 必须是字典")
        constraints = {
            str(k): Constraint.from_dict(v) for k, v in constraints_raw.items()
        }
        raw_units = mapping.get("construction_units", {})
        if not isinstance(raw_units, Mapping):
            raise PlanningConfigError("construction_units 必须为映射")
        config = cls(
            objective=Objective.from_dict(mapping["objective"]),
            variables=variables,
            constraints=constraints,
            construction_units={
                str(k): ConstructionUnit.from_dict(v) for k, v in raw_units.items()
            },
        )
        return config

    @classmethod
    def validate(cls, mapping: object) -> list[Diagnostic]:
        """校验字典形态规划配置, 返回结构化诊断(非法时非空; 不抛异常)。"""
        try:
            cls.from_dict(mapping)
            return []
        except PlanningConfigError as exc:
            return [
                make_diag(
                    PLANNING_CONFIG_INVALID,
                    params={"detail": str(exc)},
                    location={"object_type": "planning_config", "field": ""},
                )
            ]
