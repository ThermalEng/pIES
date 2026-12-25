# 热泵（`ies.device.heat_pump`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

电驱动热泵设备，按预定义性能系数（`cop[t]`）将电能高效转化为热能输出（`heat_out[t] = electricity_in[t] * cop[t]`）。`cop` 默认常值 `3.2`，支持在项目中切换为按月（`monthly`）或逐时序列（`data_full`）。

## 端口定义

| 端口名称 | 方向 | 能源介质 | 单位 |
|---|---|---|---|
| `cop` | `predefined` | `environment` | `1`（默认 `constant: 3.2`） |
| `electricity_in` | `in` | `electricity` | `kW` |
| `heat_out` | `out` | `heat` | `kW` |

## 技术参数

| 参数名称 | 角色 | 默认值 | 单位 |
|---|---|---|---|
| `rated_heat_kw` | `sizing` | `null` | `kW` |
