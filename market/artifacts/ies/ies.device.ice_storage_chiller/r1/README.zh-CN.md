# 双工况冰蓄冷主机（`ies.device.ice_storage_chiller`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

集双工况制冷主机与蓄冰槽于一体的冰蓄冷系统模型，通过共享压缩机容量包络（`direct_cool[t] + ice_charge[t] / ice_mode_derating <= rated_cooling_kw`）协调常规空调直供冷与低温制冰蓄冷两种工况。模型内置独立的空调工况性能系数（`cop_chiller`）与制冰工况性能系数（`cop_ice`），约束制冰与融冰互斥（`ice_charge[t] * ice_melt[t] = 0`），并按蓄冰容量与最大小时融冰速率（`max_melt_rate_per_hour`）刻画跨时段蓄放冷动态。

## 端口定义

| 端口名称 | 方向 | 能源介质 | 单位 | 范围 |
|---|---|---|---|---|
| `cop_chiller` | `predefined` | `environment` | `1` | `[2.0, 8.0]`（默认 `constant: 5.0`） |
| `cop_ice` | `predefined` | `environment` | `1` | `[1.5, 6.0]`（默认 `constant: 3.3`） |
| `electricity_in` | `in` | `electricity` | `kW` | `[0, +∞)` |
| `cool_out` | `out` | `cool` | `kW` | `[0, +∞)` |

## 技术参数

| 参数名称 | 角色 | 默认值 | 单位 |
|---|---|---|---|
| `rated_cooling_kw` | `sizing` | `null` | `kW` |
| `ice_capacity_kwh` | `sizing` | `null` | `kWh` |
| `ice_mode_derating` | `technical` | `0.7` | `1` |
| `max_melt_rate_per_hour` | `technical` | `0.25` | `1/h` |
| `charge_efficiency` | `technical` | `0.95` | `1` |
| `discharge_efficiency` | `technical` | `0.95` | `1` |
| `hourly_loss_rate` | `technical` | `0.002` | `1/h` |
| `initial_soc` | `technical` | `0.0` | `1` |
| `min_soc` | `technical` | `0.0` | `1` |
| `max_soc` | `technical` | `1.0` | `1` |
