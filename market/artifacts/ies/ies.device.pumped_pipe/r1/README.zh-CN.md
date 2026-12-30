# 含泵输配管道（`ies.device.pumped_pipe`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

含循环水泵的区域供热输配管道模型，同时刻画热能输送损失（`heat_out[t] = heat_in[t] * (1 - loss_rate)`）、首端输热容量上限（`rated_capacity_kw`）与循环水泵耗电耦合（`electricity_in[t] = heat_in[t] * pump_power_ratio`）。如纯热网无需接入电母线，请选用纯热传输管道（`ies.device.transport_pipe`）。

## 端口定义

| 端口名称 | 方向 | 能源介质 | 单位 | 范围 |
|---|---|---|---|---|
| `heat_in` | `in` | `heat` | `kW` | `[0, rated_capacity_kw]` |
| `electricity_in` | `in` | `electricity` | `kW` | `[0, +∞)` |
| `heat_out` | `out` | `heat` | `kW` | `[0, +∞)` |

## 技术参数

| 参数名称 | 角色 | 默认值 | 单位 |
|---|---|---|---|
| `rated_capacity_kw` | `sizing` | `null` | `kW` |
| `loss_rate` | `technical` | `0.02` | `1` |
| `pump_power_ratio` | `technical` | `0.015` | `1` |
