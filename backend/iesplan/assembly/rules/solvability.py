"""阶段 D:实际端口母线汇总与非阻断结构提示。

母线构造:理想连接按真实端口分区，设备内部输入输出不自动合并，
得 BusSummary{carrier, ports, sources, sinks, controllable, has_storage}。

结构提示用于展示。真实端口、约束和逐步数据由求解器处理。

非阻断提示:
- ASM-SOLV-006  孤立设备(无任何边,告警);
- ASM-SOLV-007  自由度提示(可控变量数 vs 平衡方程数,info);
- ASM-EDGE-008  双向-双向母线悬空风险(母线无任何确定方向端口,告警)。

真实守恒、关闭边界、状态和逐步数据进入统一分析及求解。
"""

from __future__ import annotations

from iesplan.assembly.context import (
    AssemblySpec,
    BusSummary,
    ensure_ports,
    resolve_model,
)
from iesplan.assembly.diags import (
    ASM_EDGE_LOOSE_BIDI,
    ASM_SOLV_DOF,
    ASM_SOLV_ORPHAN,
)
from iesplan.assembly.diags import make_asm_diag as make_diag
from iesplan.assembly.network import build_port_network
from iesplan.core.diagnostics import Diagnostic

# ---------------------------------------------------------------------------
# 母线构造
# ---------------------------------------------------------------------------


#: 可接入母线平衡的端口方向(predefined 为外生序列边界，由阶段 2 确认，
#: 不参与边连接与母线供需分析；blind 亦不连接)
BUS_DIRECTIONS: tuple[str, ...] = ("in", "out", "bidirectional")


def build_buses(spec: AssemblySpec, ctx) -> list[dict]:
    """Use the same port partition as generation; orphan devices warn separately.

    Invalid endpoints have already produced public input diagnostics. Exclude
    those edges from diagnostic summaries only; their blocking errors prevent
    any executable assembly artifact from being issued.
    """
    ports = ensure_ports(spec, ctx)
    connectable = {
        ref: port.carrier for ref, port in ports.items()
        if port.direction in BUS_DIRECTIONS
    }
    connections = {
        edge.id: (edge.from_port, edge.to_port)
        for edge in spec.edges
        if edge.from_port in connectable and edge.to_port in connectable
        and connectable[edge.from_port] == connectable[edge.to_port]
    }
    buses: list[dict] = []
    for bus in build_port_network(connectable, connections).buses:
        buses.append(
            {
                "carrier": bus.carrier,
                "device_ids": sorted({ports[ref].device for ref in bus.port_refs}),
                "port_refs": list(bus.port_refs),
                "source_refs": [
                    ref for ref in bus.port_refs
                    if ports[ref].direction in ("out", "bidirectional")
                ],
                "sink_refs": [
                    ref for ref in bus.port_refs
                    if ports[ref].direction in ("in", "bidirectional")
                ],
                "edge_ids": list(bus.connection_ids),
            }
        )
    return buses


# ---------------------------------------------------------------------------
# 母线级数值估算辅助
# ---------------------------------------------------------------------------


def _has_storage_state(type_spec) -> bool:
    """双向流与显式初始状态表明有跨步调节能力，不依赖状态变量的名称。"""
    return (
        type_spec is not None
        and any(i.type == "bidirectional" for i in type_spec.interfaces.values())
        and any(
            v.initial_property_ref is not None or v.initial_expression is not None
            for v in type_spec.equations.variables.values()
        )
    )


def _bus_controllable(spec: AssemblySpec, ctx, bus: dict) -> int:
    """按声明的端口与状态估算母线的可控变量数。"""
    by_device = {d.id: d for d in spec.devices}
    n = 0
    for dev_id in bus["device_ids"]:
        device = by_device.get(dev_id)
        if device is None:
            continue
        type_spec = resolve_model(ctx, device.definition_id)
        interfaces = type_spec.interfaces if type_spec is not None else {}
        if _has_storage_state(type_spec):
            n += 2
        elif any(i.type in ("out", "bidirectional") for i in interfaces.values()):
            n += 1
    return n


# ---------------------------------------------------------------------------
# 阶段 D 主流程
# ---------------------------------------------------------------------------


def run_phase_d(spec: AssemblySpec, ctx) -> tuple[list[Diagnostic], list[BusSummary]]:
    """返回端口母线汇总与非阻断提示，不按方向/峰值猜不可行。"""
    diags: list[Diagnostic] = []
    ports = ensure_ports(spec, ctx)
    n_steps = ctx.steps_per_year(spec)
    buses: list[BusSummary] = []

    for bus in build_buses(spec, ctx):
        carrier = bus["carrier"]
        loc = {"object_type": "bus", "field": f"carrier:{carrier}"}
        devices = [d for d in spec.devices if d.id in bus["device_ids"]]
        type_specs = {d.id: resolve_model(ctx, d.definition_id) for d in devices}
        has_storage = any(_has_storage_state(ts) for ts in type_specs.values())
        # ASM-EDGE-008:母线无任何确定方向端口(双向-双向悬空风险)
        directional = [r for r in bus["port_refs"] if ports[r].direction in ("in", "out")]
        if not directional:
            diags.append(
                make_diag(
                    ASM_EDGE_LOOSE_BIDI,
                    severity="warning",
                    blocking=False,
                    params={"carrier": carrier, "bus_ports": bus["port_refs"]},
                    location={"object_type": "bus", "field": f"carrier:{carrier}"},
                )
            )

        # ASM-SOLV-007:自由度提示(可控变量数 vs 平衡方程数)
        n_vars = _bus_controllable(spec, ctx, bus) if bus["edge_ids"] else 0
        if bus["edge_ids"]:
            n_eq = n_steps
            diags.append(
                make_diag(
                    ASM_SOLV_DOF,
                    severity="info",
                    blocking=False,
                    params={
                        "carrier": carrier,
                        "n_vars": n_vars,
                        "n_eq": n_eq,
                        "ratio": round(n_vars / n_eq, 6),
                    },
                    location=loc,
                )
            )

        buses.append(
            BusSummary(
                carrier=carrier,
                port_refs=bus["port_refs"],
                device_ids=bus["device_ids"],
                source_port_refs=bus["source_refs"],
                sink_port_refs=bus["sink_refs"],
                has_storage=has_storage,
                n_controllable=n_vars if bus["edge_ids"] else _bus_controllable(spec, ctx, bus),
                n_balance_eq=n_steps,
            )
        )

    # ASM-SOLV-006:孤立设备(无任何边;以边端点集合判定,排除单设备母线误报)
    edge_devices = {
        dev
        for e in spec.edges
        for dev in (e.from_port.partition(".")[0], e.to_port.partition(".")[0])
    }
    for dev in spec.devices:
        if dev.id not in edge_devices:
            diags.append(
                make_diag(
                    ASM_SOLV_ORPHAN,
                    severity="warning",
                    blocking=False,
                    params={"device": dev.id},
                    location={"object_type": "device", "object_id": dev.id},
                )
            )

    return diags, buses
