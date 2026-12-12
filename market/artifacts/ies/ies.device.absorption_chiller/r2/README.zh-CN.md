# 吸收式制冷机（`ies.device.absorption_chiller`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

利用热源输入（`heat_in`）驱动吸收式制冷出力（`cool_out`），并按辅助电耗系数（`aux_electric_ratio`）消耗少量电能。

本模型严格保持纯技术属性（不含造价与电价）；具体项目的建设费、维护费与端口能源计价均在「系统建模」的设备实例经济侧栏中独立配置。

## 端口定义

| 端口名称 | 方向 | 能源介质 | 单位 |
|---|---|---|---|
| `heat_in` | `in` | `heat` | `kW` |
| `electricity_in` | `in` | `electricity` | `kW` |
| `cool_out` | `out` | `cool` | `kW` |

## 技术参数

| 参数名称 | 默认值 | 单位 |
|---|---|---|
| `rated_cooling_kw` | `600` | `kW` |
| `thermal_cop` | `1.2` | `1` |
| `aux_electric_ratio` | `0.03` | `1` |
