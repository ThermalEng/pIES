# 冷负荷（`ies.device.cooling_load`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

建筑或园区冷负荷终端，将连接供冷端 `cool_in` 与预定义冷负荷序列 `cool_demand` 严格平衡。

本模型严格保持纯技术属性（不含造价与电价）；具体项目的建设费、维护费与端口能源计价均在「系统建模」的设备实例经济侧栏中独立配置。

## 端口定义

| 端口名称 | 方向 | 能源介质 | 单位 |
|---|---|---|---|
| `cool_in` | `in` | `cool` | `kW` |
| `cool_demand` | `predefined` | `cool` | `kW` |

## 技术参数

| 参数名称 | 默认值 | 单位 |
|---|---|---|
| `peak_cooling_kw` | `0` | `kW` |
