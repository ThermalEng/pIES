# 吸收式制冷机（`ies.device.absorption_chiller`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

利用热源输入（`heat_in`）按预定义热力性能系数（`thermal_cop[t]`）驱动吸收式制冷出力（`cool_out[t] = heat_in[t] * thermal_cop[t]`），并按辅助电耗系数（`aux_electric_ratio`）消耗少量电能。`thermal_cop` 默认常值 `1.2`，支持在项目中切换为按月（`monthly`）或逐时序列（`data_full`）。

## 端口定义

| 端口名称 | 方向 | 能源介质 | 单位 |
|---|---|---|---|
| `thermal_cop` | `predefined` | `environment` | `1`（默认 `constant: 1.2`） |
| `heat_in` | `in` | `heat` | `kW` |
| `electricity_in` | `in` | `electricity` | `kW` |
| `cool_out` | `out` | `cool` | `kW` |

## 技术参数

| 参数名称 | 角色 | 默认值 | 单位 |
|---|---|---|---|
| `rated_cooling_kw` | `sizing` | `null` | `kW` |
| `aux_electric_ratio` | `technical` | `0.03` | `1` |
