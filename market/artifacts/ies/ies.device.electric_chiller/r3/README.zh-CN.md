# 电制冷机（`ies.device.electric_chiller`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

电动压缩式制冷机，按制冷性能系数（`cop`）将输入电能（`electricity_in`）高效转换为供冷量（`cool_out`）。

本模型严格保持纯技术属性（不含造价与电价）；具体项目的建设费、维护费与端口能源计价均在「系统建模」的设备实例经济侧栏中独立配置。

## 端口定义

| 端口名称 | 方向 | 能源介质 | 单位 |
|---|---|---|---|
| `electricity_in` | `in` | `electricity` | `kW` |
| `cool_out` | `out` | `cool` | `kW` |

## 技术参数

| 参数名称 | 默认值 | 单位 |
|---|---|---|
| `rated_cooling_kw` | `500` | `kW` |
| `cop` | `4.0` | `1` |
