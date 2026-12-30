# 缓冲连续工艺负荷（`ies.device.buffered_process_load`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

用于刻画自带温度热惯性或中间物料库存缓冲带的连续工艺负荷（如冷库/冷链、电解化工、带中间料仓的破碎/泵送产线等）。模型通过缓冲带上下死区 `[min_buffer_ratio, max_buffer_ratio]`、连续最小运行下限 `min_power_ratio * rated_power_kw` 以及与步长无关的小时自耗散率 `hourly_loss_rate`，将瞬时能源输入 `electricity_in[t]` 与工艺基准消耗 `process_demand[t]` 解耦，实现经济移峰填谷与新能源消纳。

本模型严格保持纯技术属性（不含造价与电价）；具体项目的建设费、维护费与端口能源计价均在「系统建模」的设备实例经济侧栏中独立配置。

## 数学原理

在每个时间步 $t$（步长 $\Delta t = \text{step\_duration}$，单位小时）：

- **连续最小下限与额定功率上限**：
  $$\text{min\_power\_ratio} \cdot P_{\text{rated}} \le \text{electricity\_in}[t] \le P_{\text{rated}}$$
- **含自耗散的缓冲带能量平衡**：
  $$\text{buffer\_energy}[t] = \left(1 - \alpha_{\text{loss}} \Delta t\right)\text{buffer\_energy}[t-1] + \left(\text{electricity\_in}[t] \cdot \eta - \text{process\_demand}[t]\right)\Delta t$$
- **缓冲带死区上下界**：
  $$\text{min\_buffer\_ratio} \cdot E_{\text{buf}} \le \text{buffer\_energy}[t] \le \text{max\_buffer\_ratio} \cdot E_{\text{buf}}$$
- **初始缓冲状态**：
  $$\text{buffer\_energy}[-1] = \text{initial\_buffer\_ratio} \cdot E_{\text{buf}}$$

> **期末库存边界说明**：本原型约束初始缓冲库存与逐时死区上下限，但默认**不强制期末库存恢复至期初水平**（$\text{buffer\_energy}[T-1] \ge \text{buffer\_energy}[-1]$）。在多年连续仿真中该边界效应可忽略；但在典型日、短周期或不同柔性方案经济性横向比较时，净消耗期初库存（如从 `initial_buffer_ratio` 放空至 `min_buffer_ratio`）可能被计为一次性移峰收益。短周期对比如需消除该影响，建议设 `initial_buffer_ratio = min_buffer_ratio` 或通过规划期末约束强制首尾衔接。

## 多能源载体复用说明

本原型默认使用 `electricity` 载体（`electricity_in` / `process_demand`）。拖入项目画布克隆为独立设备节点后，用户可在项目节点中将 `electricity_in` 与 `process_demand` 的能源载体同步切换为 `heat`、`cool`、`steam_low` 或 `hydrogen`，无需修改任何方程即可直接建模热惯性建筑、冷库/蓄冷工艺、低压蒸汽缓冲产线或氢化工中间缓冲工艺。

## 端口定义

| 端口名称 | 方向 | 能源介质 | 单位 |
|---|---|---|---|
| `electricity_in` | `in` | `electricity` | `kW` |
| `process_demand` | `predefined` | `electricity` | `kW` |

## 技术参数

| 参数名称 | 默认值 | 单位 | 角色 |
|---|---|---|---|
| `rated_power_kw` | `null` | `kW` | `sizing` |
| `min_power_ratio` | `0.0` | `1` | `technical` |
| `buffer_capacity_kwh` | `null` | `kWh` | `sizing` |
| `conversion_efficiency` | `1.0` | `1` | `technical` |
| `hourly_loss_rate` | `0.0` | `1/h` | `technical` |
| `initial_buffer_ratio` | `0.5` | `1` | `technical` |
| `min_buffer_ratio` | `0.0` | `1` | `technical` |
| `max_buffer_ratio` | `1.0` | `1` | `technical` |
