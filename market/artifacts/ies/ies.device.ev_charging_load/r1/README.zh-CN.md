# 有序充电负荷（到离场窗口）（`ies.device.ev_charging_load`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

基于凸累计能量包络的电动汽车有序充电负荷模型。与刚性电负荷不同，本模型允许优化器在车辆停放窗口内灵活调度实际充电功率 `electricity_in[t]`（向低谷电价或高光伏出力时段平移）。对单次停放会话或**同质同步车群**（共用相同到离场边界且各车所需充电量与桩功率比例一致），本模型精确保障离场电量需求；其他多车合并至单个实例的场景下，该累计包络属于聚合外松弛（详见下文「聚合近似边界」）。

本模型严格保持纯技术属性（不含造价与电价）；具体项目的能源购售电价或需量费均在「系统建模」的设备实例经济侧栏中独立配置。

## 数学原理

在每个时间步 $t$（步长 $\Delta t = \text{step\_duration}$，单位小时）：

- **在停充电功率上限**：
  $$0 \le \text{electricity\_in}[t] \le \text{max\_charging\_power}[t]$$
- **在停电池累计电量平衡**：
  $$\text{buffered\_energy}[t] = \text{buffered\_energy}[t-1] + \left(\text{electricity\_in}[t] \cdot \eta_{\text{ch}} - \text{departure\_demand}[t]\right)\Delta t$$
- **到离场能量包络上下界**：
  $$0 \le \text{buffered\_energy}[t] \le \text{max\_buffer\_energy}[t]$$

其中 `buffered_energy[t] >= 0` 约束累计已充电量覆盖截至当步的累计离场需求；`buffered_energy[t] <= max_buffer_energy[t]` 防止到场前提前充电或在离场边界滞留多余电量。

### 聚合近似边界（多车会话）

仅当多辆车构成**同质同步车群**——既共用**相同的到离场时间窗**，又具有**一致的所需电量/桩功率比例**（等效满充时长一致）时，将其三条序列相加写入单个实例才是精确的。其他情形下，聚合累计包络仅为**外松弛近似**，**不保证单辆车的独立离场电量履约**：

- **异构重叠时间窗**：按 1 小时步长与理想效率，车辆 A 停放 3 小时需充 1 kWh、车辆 B 仅在中间第 2 小时停放且需充 1 kWh（单桩上限均为 1 kW），聚合包络允许出力 `[1, 0, 1]`，但车辆 B 在唯一在停时段实际充入为 0。
- **同时间窗但所需充电时长不同**：即便车辆 A 与 B 同在 2 小时窗口内停放且单桩上限均为 1 kW，若 A 需充 2 kWh（须满充两小时）而 B 仅需充 0.5 kWh，聚合包络允许第 1 小时充 2 kW、第 2 小时充 0.5 kW（`[2, 0.5]`），而独立约束下第 1 小时最多仅能吸收 1.5 kW（`[1.5, 1]`）。

需要独立保障各车群离场电量时，请在同一交流母线上按独立车群分别放置多个 `ies.device.ev_charging_load` 实例。

## 到离场时间窗编码数值示例

设某辆电动车于 **08:00 到场**、**18:00 离场**，需向电池充入 **40 kWh**，接入一台 **7 kW** 交流充电桩（`charging_efficiency = 0.92`，`initial_buffer_kwh = 0.0`），仿真分辨率为 1 小时（$\Delta t = 1\text{ h}$）：

| 时段（步索引 $t$） | `max_charging_power` (kW) | `max_buffer_energy` (kWh) | `departure_demand` (kW) | 物理含义 |
|---|---:|---:|---:|---|
| 00:00–08:00（$t = 0\dots7$） | `0` | `0` | `0` | 无车在停，充电功率与缓冲电量均锁定为 0 |
| 08:00–17:00（$t = 8\dots16$） | `7` | `40` | `0` | 车辆在停，可按 ≤ 7 kW 有序充电，电池侧最多累计 40 kWh |
| 17:00–18:00（$t = 17$，离场步） | `7` | `0` | `40` | 离场前最后一小时仍可充电，步末带走 40 kWh（`40 kWh / 1 h = 40 kW`） |
| 18:00–24:00（$t = 18\dots23$） | `0` | `0` | `0` | 车辆已离场，缓冲电量维持 0 |

由于离场步满足 $0 \le \text{buffered\_energy}[17] \le \text{max\_buffer\_energy}[17] = 0$，方程自动迫使 $t = 8\dots17$ 内电池侧净充入电量恰好等于 **40 kWh**（对应交流母线侧取电 $40 / 0.92 \approx 43.48\text{ kWh}$），具体充电功率由优化器自由分配至 08:00–18:00 内成本最低或绿电最充裕的时段。

> **多步长与分群建模说明**：若仿真分辨率为 15 分钟（$\Delta t = 0.25\text{ h}$），离场 40 kWh 对应的离场步等效提取功率应写为 `departure_demand = 40 / 0.25 = 160 kW`。仅对同质同步车群（相同到离场窗且充电电量/功率比例一致）可直接逐时叠加；其余需各自严格履约的多车群应拆分为多个设备实例。

## 端口定义

| 端口名称 | 方向 | 能源介质 | 单位 |
|---|---|---|---|
| `electricity_in` | `in` | `electricity` | `kW` |
| `max_charging_power` | `predefined` | `electricity` | `kW` |
| `max_buffer_energy` | `predefined` | `electricity` | `kWh` |
| `departure_demand` | `predefined` | `electricity` | `kW` |

## 技术参数

| 参数名称 | 默认值 | 单位 | 角色 |
|---|---|---|---|
| `peak_power_kw` | `null` | `kW` | `sizing` |
| `charging_efficiency` | `0.92` | `1` | `technical` |
| `initial_buffer_kwh` | `0.0` | `kWh` | `technical` |
