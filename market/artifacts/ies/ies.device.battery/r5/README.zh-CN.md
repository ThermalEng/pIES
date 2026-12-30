# 电池储能（`ies.device.battery`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

双端口电化学电池储能单元，提供独立的非负充电端口（`charge_in`）与放电端口（`discharge_out`）、单双向 PCS 额定功率（`rated_power_kw`）叠加可选非对称充电比例（`charge_power_ratio`）、时变容量保持率预定义接口（`capacity_retention`，默认常值 `1.0`）以及充放互斥与荷电状态上下界约束。

### 建模与经济配置要点

- **规模参数默认留空**：`capacity_kwh` 与 `rated_power_kw` 均默认为 `null`，计算前须在设备属性中填写固定规模或在规划页配置为容量优化变量。
- **双端口经济与跨母线耦合**：拆分 `charge_in` 与 `discharge_out` 后，可直接对 `discharge_out` 配置基于 `maintenance`（`kind: interface_flow`）的非负度电循环磨损费用；如需配置地方按放电量发放的度电补贴，请经项目 `FinanceOverrides.amounts`（`kind: device_flow` 引用 `discharge_out`）配 `direction: inflow` 的 `cash_movements` 现金流入项表达（遵循装配经济契约，`maintenance` 维护单价须为非负，不得写成负维护费）；同时支持跨交直流母线耦合（例如直流侧充电、交流侧放电）。常规交流储能可将两个端口同时连接至同一交流电母线。
- **容量衰减与保供评价器口径说明**：本设备运行期荷电上下界按 `capacity_kwh * capacity_retention[t]` 缩放，而 `ies.evaluator.reliability@1.0.0` 的 `emergency_min_soc` 应急底线按额定容量 `capacity_kwh` 计算；当绑定小于 `1.0` 的衰减序列时，解读中后期突发停电可用余量须留意该差异。
- **避免老化成本重复计提**：`CN-Mainland` 参考经济参数默认包含第 10 年整包换芯支出（`cell_replacement`，`annual_series`，`520 CNY/kWh`）。请**勿**将 `discharge_out` 上的按度电循环磨损费（`interface_flow`）与第 10 年整包换芯（`annual_series`）同时启用，每个项目应二选一避免重复计费。

## 端口定义

| 端口名称 | 方向 | 能源介质 | 单位 | 范围 / 默认绑定 |
|---|---|---|---|---|
| `charge_in` | `in` | `electricity` | `kW` | `[0, rated_power_kw]`（并受 `rated_power_kw * charge_power_ratio` 约束） |
| `discharge_out` | `out` | `electricity` | `kW` | `[0, rated_power_kw]` |
| `capacity_retention` | `predefined` | `environment` | `1` | `[0.1, 1.0]`（默认 `constant: 1.0`） |

## 技术参数

| 参数名称 | 角色 | 默认值 | 单位 |
|---|---|---|---|
| `capacity_kwh` | `sizing` | `null` | `kWh` |
| `rated_power_kw` | `sizing` | `null` | `kW` |
| `charge_power_ratio` | `technical` | `1.0` | `1` |
| `charge_efficiency` | `technical` | `0.95` | `1` |
| `discharge_efficiency` | `technical` | `0.95` | `1` |
| `initial_soc` | `technical` | `0.5` | `1` |
| `min_soc` | `technical` | `0.1` | `1` |
| `max_soc` | `technical` | `0.9` | `1` |
| `cycle_life` | `technical` | `6000` | `1` |

## 地区参考经济参数（`CN-Mainland`，含税）

- **建设费（`equip_10y`）**：`1100 CNY/kWh` × `capacity_kwh` + `350 CNY/kW` × `rated_power_kw`
- **日常运维费（`om_service`，`annual_constant`）**：`22 CNY/kWh/a` × `capacity_kwh`
- **第 10 年换芯大修（`overhaul_10y`，`annual_series`）**：`520 CNY/kWh` × `capacity_kwh`（若改用 `discharge_out` 按度电 `interface_flow` 循环磨损计费，请移除或归零本项）
