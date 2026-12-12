# 燃气热电联产机组（`ies.device.chp`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

燃气热电联产机组，消耗天然气（`gas_in`）同时输出电力（`electric_out`）与热能（`heat_out`），按热/电转换效率分别约束。

本模型严格保持纯技术属性（不含造价与电价）；具体项目的建设费、维护费与端口能源计价均在「系统建模」的设备实例经济侧栏中独立配置。

## 端口定义

| 端口名称 | 方向 | 能源介质 | 单位 |
|---|---|---|---|
| `gas_in` | `in` | `gas` | `m3/h` |
| `electric_out` | `out` | `electricity` | `kW` |
| `heat_out` | `out` | `heat` | `kW` |

## 技术参数

| 参数名称 | 默认值 | 单位 |
|---|---|---|
| `rated_electric_kw` | `1000` | `kW` |
| `electric_efficiency` | `0.4` | `1` |
| `thermal_efficiency` | `0.45` | `1` |
| `lhv_kwh_per_m3` | `9.97` | `kWh/m3` |
