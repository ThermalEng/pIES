# 传输管道（`ies.device.transport_pipe`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

纯热力输送管道模型，刻画热能从首端（`heat_in`）向末端（`heat_out`）按比例损失率（`loss_rate`）发生的输送衰减，并以额定输送热功率（`rated_capacity_kw`）限制入口最大流量。本模型不设电端口，避免纯热网拓扑中因未接电端口而被强制钳零；如需计及循环水泵电耗，请选用含泵输配管道（`ies.device.pumped_pipe`）。

## 端口定义

| 端口名称 | 方向 | 能源介质 | 单位 | 范围 |
|---|---|---|---|---|
| `heat_in` | `in` | `heat` | `kW` | `[0, rated_capacity_kw]` |
| `heat_out` | `out` | `heat` | `kW` | `[0, +∞)` |

## 技术参数

| 参数名称 | 角色 | 默认值 | 单位 |
|---|---|---|---|
| `rated_capacity_kw` | `sizing` | `null` | `kW` |
| `loss_rate` | `technical` | `0.02` | `1` |
