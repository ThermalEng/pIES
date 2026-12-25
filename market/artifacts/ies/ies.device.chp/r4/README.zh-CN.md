# 燃气热电联产机组（`ies.device.chp`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

燃气热电联产机组，消耗天然气（`gas_in`）按刚性热电耦合关系同时输出电力（`electric_out[t] = gas_in[t] * lhv_kwh_per_m3 * electric_efficiency[t]`）与热能（`heat_out[t] = gas_in[t] * lhv_kwh_per_m3 * thermal_efficiency[t]`）。发电效率（`0.4`）与热效率（`0.45`）均作为预定义接口暴露，夏季纯发电时可通过 `monthly` 模式将 5–9 月 `thermal_efficiency` 设为 `0`。

## 端口定义

| 端口名称 | 方向 | 能源介质 | 单位 |
|---|---|---|---|
| `electric_efficiency` | `predefined` | `environment` | `1`（默认 `constant: 0.4`） |
| `thermal_efficiency` | `predefined` | `environment` | `1`（默认 `constant: 0.45`） |
| `gas_in` | `in` | `gas` | `m3/h` |
| `electric_out` | `out` | `electricity` | `kW` |
| `heat_out` | `out` | `heat` | `kW` |

## 技术参数

| 参数名称 | 角色 | 默认值 | 单位 |
|---|---|---|---|
| `rated_electric_kw` | `sizing` | `null` | `kW` |
| `lhv_kwh_per_m3` | `constant` | `9.97` | `kWh/m3` |
