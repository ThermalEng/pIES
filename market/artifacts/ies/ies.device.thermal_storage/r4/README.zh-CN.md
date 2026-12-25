# 蓄热储能罐（`ies.device.thermal_storage`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

双向储热罐单元，包含充放热效率、与时间步长无关的小时散热损失率（`hourly_loss_rate`，方程中乘以 `step_duration`）及最小/最大储热荷电约束。

## 端口定义

| 端口名称 | 方向 | 能源介质 | 单位 |
|---|---|---|---|
| `heat` | `bidirectional` | `heat` | `kW` |

## 技术参数

| 参数名称 | 角色 | 默认值 | 单位 |
|---|---|---|---|
| `capacity_kwh` | `sizing` | `null` | `kWh` |
| `rated_power_kw` | `sizing` | `null` | `kW` |
| `charge_efficiency` | `technical` | `0.96` | `1` |
| `discharge_efficiency` | `technical` | `0.96` | `1` |
| `hourly_loss_rate` | `technical` | `0.005` | `1/h` |
| `initial_soc` | `technical` | `0.5` | `1` |
| `min_soc` | `technical` | `0.1` | `1` |
| `max_soc` | `technical` | `0.95` | `1` |
