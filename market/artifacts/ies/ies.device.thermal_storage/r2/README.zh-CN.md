# 蓄热储能罐（`ies.device.thermal_storage`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

双向储热罐单元，包含充放热效率、静态保温率（`standby_retention`）及最小/最大储热荷电约束。

本模型严格保持纯技术属性（不含造价与电价）；具体项目的建设费、维护费与端口能源计价均在「系统建模」的设备实例经济侧栏中独立配置。

## 端口定义

| 端口名称 | 方向 | 能源介质 | 单位 |
|---|---|---|---|
| `heat` | `bidirectional` | `heat` | `kW` |

## 技术参数

| 参数名称 | 默认值 | 单位 |
|---|---|---|
| `capacity_kwh` | `2000` | `kWh` |
| `rated_power_kw` | `500` | `kW` |
| `charge_efficiency` | `0.96` | `1` |
| `discharge_efficiency` | `0.96` | `1` |
| `standby_retention` | `0.99` | `1` |
| `initial_soc` | `0.5` | `1` |
| `min_soc` | `0.1` | `1` |
| `max_soc` | `0.95` | `1` |
