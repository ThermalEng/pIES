# 余热源热泵（`ies.device.waste_heat_pump`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

面向工业低温余热回收提质场景的电动热泵模型。相较环境源热泵（`ies.device.heat_pump`），本模型同时显式约束性能系数方程（`heat_out[t] = electricity_in[t] * cop[t]`）与热力学第一定律能量守恒方程（`waste_heat_in[t] = heat_out[t] - electricity_in[t]`），确保供热出力严格受限于实际可获取的上游余热流（`waste_heat_in`）。

## 端口定义

| 端口名称 | 方向 | 能源介质 | 单位 | 范围 |
|---|---|---|---|---|
| `cop` | `predefined` | `environment` | `1` | `[1.5, 8.0]`（默认 `constant: 4.0`） |
| `electricity_in` | `in` | `electricity` | `kW` | `[0, +∞)` |
| `waste_heat_in` | `in` | `waste_heat` | `kW` | `[0, +∞)` |
| `heat_out` | `out` | `heat` | `kW` | `[0, rated_heat_kw]` |

## 技术参数

| 参数名称 | 角色 | 默认值 | 单位 |
|---|---|---|---|
| `rated_heat_kw` | `sizing` | `null` | `kW` |
