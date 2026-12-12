# 燃气锅炉（`ies.device.gas_boiler`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

燃气锅炉设备，按燃料低位热值（`lhv_kwh_per_m3`）与热效率（`thermal_efficiency`）将燃气消耗转换为供热功率（`heat_out`）。

本模型严格保持纯技术属性（不含造价与电价）；具体项目的建设费、维护费与端口能源计价均在「系统建模」的设备实例经济侧栏中独立配置。

## 端口定义

| 端口名称 | 方向 | 能源介质 | 单位 |
|---|---|---|---|
| `gas_in` | `in` | `gas` | `m3/h` |
| `heat_out` | `out` | `heat` | `kW` |

## 技术参数

| 参数名称 | 默认值 | 单位 |
|---|---|---|
| `rated_heat_kw` | `500` | `kW` |
| `thermal_efficiency` | `0.9` | `1` |
| `lhv_kwh_per_m3` | `9.97` | `kWh/m3` |
