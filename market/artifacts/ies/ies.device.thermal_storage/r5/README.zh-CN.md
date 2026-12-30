# 蓄热储能罐（`ies.device.thermal_storage`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

双端口显热/潜热蓄热储能罐单元，提供独立的非负蓄热端口（`heat_in`）与放热端口（`heat_out`）、非对称充放功率规模参数（`max_charge_kw` 与 `max_discharge_kw`）、与时间步长无关的小时散热损失率（`hourly_loss_rate`，方程中乘以 `step_duration`）以及充放互斥与最小/最大储热荷电约束。

### 建模与拓扑要点

- **非对称充放功率独立选型**：`capacity_kwh`、`max_charge_kw` 与 `max_discharge_kw` 均默认为 `null`，支持对蓄热侧与放热侧换热器及循环泵分别设定固定规模或作为独立规划变量求解（如低谷短时大功率蓄热、全天平稳放热）。
- **跨温级/跨压级母线单向隔离防倒流**：将 `heat_in`（`in`）与 `heat_out`（`out`）拆分为独立单向端口后，可连接至不同温度或压力等级的热母线（高品位热源母线蓄热、低品位供热母线放热），在拓扑与物理上天然阻止热量反向窜流；单温级热网场景将两端口同时接入同一热母线即可。

## 端口定义

| 端口名称 | 方向 | 能源介质 | 单位 | 范围 |
|---|---|---|---|---|
| `heat_in` | `in` | `heat` | `kW` | `[0, max_charge_kw]` |
| `heat_out` | `out` | `heat` | `kW` | `[0, max_discharge_kw]` |

## 技术参数

| 参数名称 | 角色 | 默认值 | 单位 |
|---|---|---|---|
| `capacity_kwh` | `sizing` | `null` | `kWh` |
| `max_charge_kw` | `sizing` | `null` | `kW` |
| `max_discharge_kw` | `sizing` | `null` | `kW` |
| `charge_efficiency` | `technical` | `0.96` | `1` |
| `discharge_efficiency` | `technical` | `0.96` | `1` |
| `hourly_loss_rate` | `technical` | `0.005` | `1/h` |
| `initial_soc` | `technical` | `0.5` | `1` |
| `min_soc` | `technical` | `0.1` | `1` |
| `max_soc` | `technical` | `0.95` | `1` |

## 地区参考经济参数（`CN-Mainland`，含税）

- **建设费（`equip_10y`）**：`120 CNY/kWh` × `capacity_kwh` + `75 CNY/kW` × `max_charge_kw` + `75 CNY/kW` × `max_discharge_kw`
- **日常运维费（`om_service`，`annual_constant`）**：`3 CNY/kWh/a` × `capacity_kwh`
