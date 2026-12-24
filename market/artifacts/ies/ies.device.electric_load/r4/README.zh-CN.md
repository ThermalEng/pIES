# 电负荷（`ies.device.electric_load`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

园区电负荷终端，要求输入电功率（`electricity_in`）实时满足预定义电负荷序列 `electricity_demand`。

本模型严格保持纯技术属性（不含造价与电价）；具体项目的建设费、维护费与端口能源计价均在「系统建模」的设备实例经济侧栏中独立配置。

## 端口定义

| 端口名称 | 方向 | 能源介质 | 单位 |
|---|---|---|---|
| `electricity_in` | `in` | `electricity` | `kW` |
| `electricity_demand` | `predefined` | `electricity` | `kW` |

## 技术参数

| 参数名称 | 默认值 | 单位 |
|---|---|---|
| `peak_power_kw` | `0` | `kW` |
