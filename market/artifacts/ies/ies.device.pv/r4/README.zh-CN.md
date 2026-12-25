# 光伏（`ies.device.pv`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

基于单位装机出力曲线（`unit_output`，单位 `kW/kWp`）与装机规模（`installed_capacity_kwp`）线性缩放光伏发电出力，并内置弃光内部变量 `curtailment`（`electric_out[t] + curtailment[t] = installed_capacity_kwp * unit_output[t]`）。复杂光照、倾角、天气与温度衰减由外部工具或光伏数据生成器插件提供。

模型内的 `regional_economics` 仅提供地区默认参考值；具体项目的建设费、维护费与端口能源计价均在「系统建模」的设备实例经济侧栏中独立配置。

## 端口定义

| 端口名称 | 方向 | 能源介质 | 单位 |
|---|---|---|---|
| `unit_output` | `predefined` | `solar` | `kW/kWp` |
| `electric_out` | `out` | `electricity` | `kW` |

## 技术参数

| 参数名称 | 角色 | 默认值 | 单位 |
|---|---|---|---|
| `installed_capacity_kwp` | `sizing` | `null` | `kWp` |

## 内部变量

| 变量名称 | 取值范围 | 单位 |
|---|---|---|
| `curtailment` | `>= 0` | `kW` |
