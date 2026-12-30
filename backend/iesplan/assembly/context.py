"""装配共享上下文层:端口/模型解析、单位量纲、电网识别、母线汇总类型、检查上下文。

校验器图与系统阶段经 ``iesplan.assembly.rules`` 消费本模块公开接口;
端口推导结果缓存到 ``CheckContext.resolved_ports``。

依赖方向:context → schema/diags + core + devices 公开门面
(``iesplan.devices`` 的 ``__init__`` 门面);不依赖 services/engines/worker。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from iesplan.assembly.schema import (
    QUANTITY_FLOW,
    QUANTITY_POWER,
    QUANTITY_SIGNAL,
    AssemblyDevice,
    AssemblyPort,
    AssemblySpec,
)
from iesplan.core import units
from iesplan.core.contracts import is_leap_year
from iesplan.core.econ_units import unit_category, units_compatible
from iesplan.core.errors import AppError
from iesplan.devices import CONNECTABLE_TYPES
from iesplan.devices import DeviceModelDocument as DeviceTypeSpec

# ---------------------------------------------------------------------------
# 常量与业务表(与 application/models 同约定;本模块独立声明,不依赖 services)
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# 上下文与母线汇总类型
# ---------------------------------------------------------------------------


#: 分辨率 → 每日步数(全项目统一计算分辨率, 均能确定性切分一天)
_STEPS_PER_DAY: dict[str, int] = {"15min": 96, "30min": 48, "1h": 24}


def steps_for_year(resolution: str, year: int) -> int:
    """分辨率 + 公历年 → 该年步数(分辨率 × 365/366 天; 未知分辨率抛错, 不猜测)。"""
    per_day = _STEPS_PER_DAY.get(resolution)
    if per_day is None:
        raise AppError(
            f"未知计算分辨率: {resolution!r}",
            code="SYS-CFG-001",
            message_key="ies.diag.store.config_invalid",
            params={"resolution": resolution},
        )
    return per_day * (366 if is_leap_year(year) else 365)


@dataclass(slots=True)
class CheckContext:
    """检查上下文:注册表快照/基线步数/数据集元信息。

    年步数与基线分辨率由调用方(校验器)从项目计算基线显式推导后传入;
    上下文不保存时间轴、不做默认推导。
    """

    registry: dict[str, DeviceTypeSpec] | None = None  # type_id → 设备模型命令规格
    baseline_resolution: str | None = None  # 项目基线 resolution(15min/30min/1h)
    period_steps: int | None = None  # 基线年步数(分辨率 × 365/366)
    seed: int | None = None
    max_diags: int = 200  # 单次检查诊断上限(防风暴)
    resolved_ports: dict[str, AssemblyPort] | None = None  # 内部缓存:ref → 端口(注册表推导)

    def steps_per_year(self, spec: AssemblySpec) -> int:
        """年步数: 必须由调用方显式传入。"""
        if self.period_steps is None or self.period_steps <= 0:
            raise AppError(
                "检查上下文缺少年步数(调用方必须从项目基线显式推导传入)",
                code="SYS-CFG-001",
                message_key="ies.diag.store.config_invalid",
                params={},
            )
        return self.period_steps


@dataclass(slots=True)
class BusSummary:
    """母线汇总(阶段 D 产物,随 CheckResult 返回供 UI/审计)。

    母线 = 理想连接的真实端口分区；设备内部端口不自动连通。
    """

    carrier: str
    port_refs: list[str] = field(default_factory=list)
    device_ids: list[str] = field(default_factory=list)
    source_port_refs: list[str] = field(default_factory=list)
    sink_port_refs: list[str] = field(default_factory=list)
    has_storage: bool = False
    n_controllable: int = 0  # 可控变量数(自由度提示)
    n_balance_eq: int = 0  # 平衡方程数(步数×载体数)


# ---------------------------------------------------------------------------
# 模型解析
# ---------------------------------------------------------------------------


def resolve_model(ctx: CheckContext, model: str) -> DeviceTypeSpec | None:
    """解析模型引用:按裸 device id 返回类型规格(2.0 已拒绝 @ 钉选，无版本拆分)。

    未注册返回 None: 装配禁止用合成/兜底规格伪装可装配视图,
    未注册类型必须被装配显式阻断。transport_pipe 为普通 2.0 设备，
    不再单独判别。
    """
    return ctx.registry.get(model) if ctx.registry is not None else None


# ---------------------------------------------------------------------------
# 端口解析(注册表推导 + 显式覆盖)
# ---------------------------------------------------------------------------


def _quantity_for_unit(unit: str) -> str:
    """按端口物理单位量纲推导装配物理量类别(不依赖封闭载体白名单)。"""
    try:
        dims = dict(units.dims_of(unit))
    except units.UnitError:
        return QUANTITY_SIGNAL
    if not dims:
        return QUANTITY_SIGNAL
    if dims == {"power": 1}:
        return QUANTITY_POWER
    if "volume" in dims or "mass" in dims:
        return QUANTITY_FLOW
    return ",".join(f"{k}:{v}" for k, v in sorted(dims.items()))


def yaml_device_ports(device: AssemblyDevice, spec: DeviceTypeSpec) -> list[AssemblyPort]:
    """从已解析的设备文档取可连接端口定义 → AssemblyPort 列表(权威来源)。

    按接口类型 ``in`` / ``out`` / ``bidirectional`` 与端口物理单位推导可连接端口，
    不限制自定义 ``carrier`` 名称；``predefined`` 与 ``blind`` 接口永不进入连接端口
    与母线平衡。调用方传入的必须是装配上下文已解析的文档(公开目录或本项目已保存模型),
    本函数不再旁路读取目录，也不做静态回退。
    """
    ports: list[AssemblyPort] = []
    for name, interface in spec.interfaces.items():
        if interface.type not in CONNECTABLE_TYPES:
            continue  # predefined 与 blind 端口不参与连接或母线平衡
        unit = interface.unit
        qty = _quantity_for_unit(unit)
        ports.append(
            AssemblyPort(
                device=device.id,
                name=name,
                carrier=interface.carrier,
                direction=interface.type,
                quantity=qty,
                unit=unit,
            )
        )
    return ports


def derive_device_ports(spec: AssemblySpec, ctx: CheckContext, device: AssemblyDevice) -> list[AssemblyPort]:
    """设备端口推导(RR-P2-05: devices 2.0 正式注册端口为唯一权威,无回退)。

    已注册设备取注册表端口声明;未注册设备(含未走 2.0 正式注册的
    自定义类型)端口无从推导,返回空列表(未注册由校验器阻断),
    不再按显式端口声明回退。端口载体/方向/量纲一律以注册表为准，
    2.0 无显式覆盖入口。
    """
    type_spec = resolve_model(ctx, device.id) or resolve_model(ctx, device.definition_id)
    if type_spec is None:
        return []  # 节点未解析,端口无从推导
    assert type_spec.device is not None
    return yaml_device_ports(device, type_spec)


def resolve_ports(spec: AssemblySpec, ctx: CheckContext) -> dict[str, AssemblyPort]:
    """全量端口解析(ref → AssemblyPort),结果缓存到 ctx.resolved_ports。

    端口唯一来自注册表推导(transport_pipe 为普通 2.0 设备,同列 devices)。
    """
    resolved: dict[str, AssemblyPort] = {}
    for device in spec.devices:
        for port in derive_device_ports(spec, ctx, device):
            resolved[port.ref] = port
    ctx.resolved_ports = resolved
    return resolved


def ensure_ports(spec: AssemblySpec, ctx: CheckContext) -> dict[str, AssemblyPort]:
    """惰性端口解析(各阶段规则入口保证 resolved_ports 已就绪)。"""
    if ctx.resolved_ports is None:
        return resolve_ports(spec, ctx)
    return ctx.resolved_ports


# ---------------------------------------------------------------------------
# 单位量纲辅助(复用 core.econ_units)
# ---------------------------------------------------------------------------


def to_watts(value: float | None, unit: str | None) -> float | None:
    """业务单位数值 → W(仅当单位可换算到 W;否则 None)。"""
    if value is None:
        return None
    try:
        return units.convert(float(value), unit or "W", "W")
    except units.UnitError:
        return None


__all__ = [
    "steps_for_year",
    "CheckContext",
    "BusSummary",
    "AssemblySpec",
    "AssemblyDevice",
    "AssemblyPort",
    "DeviceTypeSpec",
    "resolve_model",
    "yaml_device_ports",
    "derive_device_ports",
    "resolve_ports",
    "ensure_ports",
    "unit_category",
    "units_compatible",
    "to_watts",
]
