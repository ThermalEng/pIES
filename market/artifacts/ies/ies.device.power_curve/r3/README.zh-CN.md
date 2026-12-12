# 单位装机出力（电）（`ies.device.power_curve`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

按装机归一化的发电设备，将预定义单位装机出力曲线（`unit_output`）与额定装机容量（`installed_capacity_kw`）相乘得到发电输出。

本模型严格保持纯技术属性（不含造价与电价）；具体项目的建设费、维护费与端口能源计价均在「系统建模」的设备实例经济侧栏中独立配置。

## 端口定义

| 端口名称 | 方向 | 能源介质 | 单位 |
|---|---|---|---|
| `unit_output` | `predefined` | `electricity` | `1` |
| `electric_out` | `out` | `electricity` | `kW` |

## 技术参数

| 参数名称 | 默认值 | 单位 |
|---|---|---|
| `installed_capacity_kw` | `100` | `kW` |
