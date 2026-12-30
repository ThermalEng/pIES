# 燃气热电联产机组（`ies.device.chp`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

灵活抽凝/背压燃气热电联产机组模型，采用线性多边形热电可行域刻画发电出力与供热抽汽之间的耦合包络，同时集成热力学第一定律综合效率上限（`max_overall_efficiency`）与跨时段发电爬坡约束（`ramp_rate_per_hour`）。将 `power_loss_per_heat` 设为 `0` 可退化为余热回收型内燃机/燃机，将 `min_heat_to_power` 设为等于 `max_heat_to_power` 可退化为刚性背压运行模式。

## 端口定义

| 端口名称 | 方向 | 能源介质 | 单位 | 范围 |
|---|---|---|---|---|
| `electric_efficiency` | `predefined` | `environment` | `1` | `[0.1, 0.7]`（默认 `constant: 0.4`） |
| `gas_in` | `in` | `gas` | `m3/h` | `[0, +∞)` |
| `electric_out` | `out` | `electricity` | `kW` | `[0, rated_electric_kw]` |
| `heat_out` | `out` | `heat` | `kW` | `[0, +∞)` |

## 技术参数

| 参数名称 | 角色 | 默认值 | 单位 |
|---|---|---|---|
| `rated_electric_kw` | `sizing` | `null` | `kW` |
| `lhv_kwh_per_m3` | `constant` | `9.97` | `kWh/m3` |
| `power_loss_per_heat` | `technical` | `0.15` | `1` |
| `min_heat_to_power` | `technical` | `0.0` | `1` |
| `max_heat_to_power` | `technical` | `1.2` | `1` |
| `max_overall_efficiency` | `technical` | `0.88` | `1` |
| `ramp_rate_per_hour` | `technical` | `1.0` | `1/h` |
| `initial_output_ratio` | `technical` | `0.0` | `1` |
