# 风力发电机组（`ies.device.wind_turbine`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

风力发电机组，将预定义风电出力系数曲线（`wind_capacity_factor`）与装机规模及可用率相乘，并内置弃风内部变量 `curtailment`（`electric_out[t] + curtailment[t] = rated_capacity_kw * availability_factor * wind_capacity_factor[t]`）。

## 端口定义

| 端口名称 | 方向 | 能源介质 | 单位 |
|---|---|---|---|
| `wind_capacity_factor` | `predefined` | `wind` | `1` |
| `electric_out` | `out` | `electricity` | `kW` |

## 技术参数

| 参数名称 | 角色 | 默认值 | 单位 |
|---|---|---|---|
| `rated_capacity_kw` | `sizing` | `null` | `kW` |
| `availability_factor` | `technical` | `0.98` | `1` |

## 内部变量

| 变量名称 | 取值范围 | 单位 |
|---|---|---|
| `curtailment` | `>= 0` | `kW` |
