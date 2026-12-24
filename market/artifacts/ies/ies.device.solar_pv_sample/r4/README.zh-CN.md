# 光伏示例组件（`ies.device.solar_pv_sample`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

教学与测试示例光伏组件，基于太阳辐照度（`solar_irradiance`）与峰值容量（`rated_capacity_kwp`）按比例发电。

本模型严格保持纯技术属性（不含造价与电价）；具体项目的建设费、维护费与端口能源计价均在「系统建模」的设备实例经济侧栏中独立配置。

## 端口定义

| 端口名称 | 方向 | 能源介质 | 单位 |
|---|---|---|---|
| `solar_irradiance` | `predefined` | `solar` | `W/m2` |
| `electric_out` | `out` | `electricity` | `kW` |

## 技术参数

| 参数名称 | 默认值 | 单位 |
|---|---|---|
| `rated_capacity_kwp` | `100` | `kWp` |
| `reference_irradiance` | `1000` | `W/m2` |
