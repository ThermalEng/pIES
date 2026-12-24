# 光伏（`ies.device.pv`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

基于太阳辐照度与环境温度物理模型计算光伏发电出力，包含温度系数（`temp_coeff`）与标准测试条件修正。

本模型严格保持纯技术属性（不含造价与电价）；具体项目的建设费、维护费与端口能源计价均在「系统建模」的设备实例经济侧栏中独立配置。

## 端口定义

| 端口名称 | 方向 | 能源介质 | 单位 |
|---|---|---|---|
| `solar_irradiance` | `predefined` | `solar` | `W/m2` |
| `ambient_temperature` | `predefined` | `environment` | `°C` |
| `electric_out` | `out` | `electricity` | `kW` |

## 技术参数

| 参数名称 | 默认值 | 单位 |
|---|---|---|
| `rated_capacity_kwp` | `100` | `kWp` |
| `reference_irradiance` | `1000` | `W/m2` |
| `temp_coeff` | `-0.004` | `1` |
| `stc_reference_temperature` | `298.15` | `K` |
