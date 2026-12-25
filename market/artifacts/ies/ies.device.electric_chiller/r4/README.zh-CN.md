# 电制冷机（`ies.device.electric_chiller`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

电动压缩式制冷机，按预定义制冷性能系数（`cop[t]`）将输入电能（`electricity_in`）高效转换为供冷量（`cool_out[t] = electricity_in[t] * cop[t]`）。`cop` 默认常值 `4.0`，支持在项目中切换为按月（`monthly`）或逐时序列（`data_full`）。

## 端口定义

| 端口名称 | 方向 | 能源介质 | 单位 |
|---|---|---|---|
| `cop` | `predefined` | `environment` | `1`（默认 `constant: 4.0`） |
| `electricity_in` | `in` | `electricity` | `kW` |
| `cool_out` | `out` | `cool` | `kW` |

## 技术参数

| 参数名称 | 角色 | 默认值 | 单位 |
|---|---|---|---|
| `rated_cooling_kw` | `sizing` | `null` | `kW` |
