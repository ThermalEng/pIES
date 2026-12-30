# 分级可削减关键负荷（`ies.device.curtailable_critical_load`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

将总负荷需求 `electricity_demand[t]` 拆分为两级的可靠保供与可削减负荷模型：

- **一级不可削减保底负荷**：$\text{min\_served\_ratio} \cdot \text{electricity\_demand}[t]$，任意时间步必须硬性满足；
- **二级可削减负荷**：$(1 - \text{min\_served\_ratio}) \cdot \text{electricity\_demand}[t]$，允许在经济优化或故障工况下削减，并由非负内部变量 `unserved[t]` 显式追踪缺供功率。

与官方 `ies.device.electric_load`、`ies.device.heat_load` 及 `ies.device.cooling_load` 保持一致，本原型不附带 `regional_economics` 预设，避免纯成本优化项目意外引入虚构售能收入。

## 数学原理

在每个时间步 $t$：

- **负荷平衡与缺供追踪**：
  $$\text{unserved}[t] = \text{electricity\_demand}[t] - \text{electricity\_in}[t], \quad \text{unserved}[t] \ge 0$$
- **一级硬性保底约束**：
  $$\text{electricity\_in}[t] \ge \text{min\_served\_ratio} \cdot \text{electricity\_demand}[t]$$

当 `min_served_ratio = 0.0` 时允许全量削减，适用于 N-1 故障或极端缺供工况下完整量化缺供电量；例如设为 `0.6` 时，硬性保障 60% 一级关键负荷不断电，仅允许在其余 40% 二级负荷范围内削减。

## VOLL / 缺供惩罚配置方法

由于本设备默认不含经济参数，若直接做纯成本最小化，优化器倾向于把二级负荷全部削减。按如下两步即可准确引入失负荷价值（VOLL）或保供激励：

1. **在 `electricity_in` 端口附加 VOLL / 保供价值激励**：为 `electricity_in` 配置单价为 $V$（如失负荷价值，单位 `CNY/kWh`）的保供价值——推荐通过项目 `FinanceOverrides.amounts`（`kind: device_flow` 引用 `electricity_in`）配 `direction: inflow` 的 `cash_movements`，或在设备实例经济配置（存量资产 `energy_tariffs`）中配置 `direction: sale` 能源单价。只要边际供能成本低于 $V$，优化器就会优先满足负荷而非削减。
2. **税前恒等式与税后净现值等价条件**：在税前口径下，
   $$V \cdot \text{unserved}[t] = V \cdot \text{electricity\_demand}[t] - V \cdot \text{electricity\_in}[t]$$
   其中 $\sum_t V \cdot \text{electricity\_demand}[t]\Delta t$ 为与调度无关的已知常数。通过 `FinanceOverrides` 扣除该常数基准后，**仅当“已供激励流入”与“常数基准流出”采用完全一致的税务口径与相同确认周期时**（推荐做法：在 `FinanceOverrides` 中将两项均写为同一周期轴上 `tax_category: null` 的不计税纯现金流 `cash_movements`），才在税后 NPV 与现金流上严格等价于纯缺供净惩罚（$-V \cdot \text{unserved}$）。若将 `electricity_in` 记作应税售能收入而仅在年尺度扣除常数流出，则一般无法消除增值税、所得税及确认时点差异。

## 多能源载体复用（工业蒸汽 / 供热 N-1 缺供分析）

本原型默认使用 `electricity` 载体。拖入项目画布后，可在项目设备节点中将 `electricity_in` 与 `electricity_demand` 的载体同步切换为 `steam_high` 或 `heat`，直接用于工业高压蒸汽或园区供热系统的 N-1 缺供量化与保供评估。

## 与可靠性评价器 `ies.evaluator.reliability@1.0.0` 的原生兼容

本模型变量命名与官方「停电保供与可靠性评价器」（`ies.evaluator.reliability@1.0.0`）的默认配置开箱即用、无缝匹配：

- `load_variable_ids` 默认包含 `electricity_in`（已供功率）；
- `unserved_variable_ids` 默认包含 `unserved`（常规未供/削减功率，评价器会自动将其与 `electricity_in` 相加还原真实关键负荷需求，并单独统计 `routine_unserved_kwh`）。

## 端口定义

| 端口名称 | 方向 | 能源介质 | 单位 |
|---|---|---|---|
| `electricity_in` | `in` | `electricity` | `kW` |
| `electricity_demand` | `predefined` | `electricity` | `kW` |

## 技术参数

| 参数名称 | 默认值 | 单位 | 角色 |
|---|---|---|---|
| `peak_power_kw` | `null` | `kW` | `sizing` |
| `min_served_ratio` | `0.0` | `1` | `technical` |
