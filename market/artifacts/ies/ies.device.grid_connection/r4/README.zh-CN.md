# 电网连接（`ies.device.grid_connection`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

公共电网并网口边界设备，拆分上网外售与电网购入端口，天然适配在存量实例上分别绑定购电电价、上网电价与按月需量电费。

本模型严格保持纯技术属性（不含造价与电价）；具体项目的建设费、维护费与端口能源计价均在「系统建模」的设备实例经济侧栏中独立配置。

## 端口定义

| 端口名称 | 方向 | 能源介质 | 单位 |
|---|---|---|---|
| `electricity_import` | `out` | `electricity` | `kW` |
| `electricity_export` | `in` | `electricity` | `kW` |

## 技术参数

| 参数名称 | 默认值 | 单位 |
|---|---|---|
| `max_import_power_kw` | `0` | `kW` |
| `max_export_power_kw` | `0` | `kW` |
