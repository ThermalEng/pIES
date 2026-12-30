# 蒸汽减温减压器（`ies.device.steam_prv`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

工业多级蒸汽管网专用的单向降品位设备，将高压蒸汽母线（`steam_high_in`）按热效率（`thermal_efficiency`）节流减温减压后向低压蒸汽母线（`steam_low_out`）供汽。通过分离 `steam_high` 与 `steam_low` 两种单向载体端口，从物理拓扑上严格禁止低压蒸汽逆向补入高压母线。

## 端口定义

| 端口名称 | 方向 | 能源介质 | 单位 | 范围 |
|---|---|---|---|---|
| `steam_high_in` | `in` | `steam_high` | `kW` | `[0, +∞)` |
| `steam_low_out` | `out` | `steam_low` | `kW` | `[0, rated_steam_kw]` |

## 技术参数

| 参数名称 | 角色 | 默认值 | 单位 |
|---|---|---|---|
| `rated_steam_kw` | `sizing` | `null` | `kW` |
| `thermal_efficiency` | `technical` | `0.99` | `1` |
