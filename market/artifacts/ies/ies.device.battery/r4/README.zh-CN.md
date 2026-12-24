# 电池储能（`ies.device.battery`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

电化学双向储能单元，内置 `[min_soc, max_soc]` 荷电状态约束、充放电效率与跨时段能量平衡方程。

本模型严格保持纯技术属性（不含造价与电价）；具体项目的建设费、维护费与端口能源计价均在「系统建模」的设备实例经济侧栏中独立配置。

## 端口定义

| 端口名称 | 方向 | 能源介质 | 单位 |
|---|---|---|---|
| `electricity` | `bidirectional` | `electricity` | `kW` |

## 技术参数

| 参数名称 | 默认值 | 单位 |
|---|---|---|
| `capacity_kwh` | `1000` | `kWh` |
| `rated_power_kw` | `500` | `kW` |
| `charge_efficiency` | `0.95` | `1` |
| `discharge_efficiency` | `0.95` | `1` |
| `initial_soc` | `0.5` | `1` |
| `min_soc` | `0.1` | `1` |
| `max_soc` | `0.9` | `1` |
| `cycle_life` | `6000` | `1` |
