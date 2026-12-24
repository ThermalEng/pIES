# 风力发电机组（`ies.device.wind_turbine`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

风力发电机组，将预定义风电出力系数曲线（`wind_capacity_factor`）与额定容量及可利用率相乘得到上网电力。

本模型严格保持纯技术属性（不含造价与电价）；具体项目的建设费、维护费与端口能源计价均在「系统建模」的设备实例经济侧栏中独立配置。

## 端口定义

| 端口名称 | 方向 | 能源介质 | 单位 |
|---|---|---|---|
| `wind_capacity_factor` | `predefined` | `wind` | `1` |
| `electric_out` | `out` | `electricity` | `kW` |

## 技术参数

| 参数名称 | 默认值 | 单位 |
|---|---|---|
| `rated_capacity_kw` | `1000` | `kW` |
| `availability_factor` | `0.98` | `1` |
