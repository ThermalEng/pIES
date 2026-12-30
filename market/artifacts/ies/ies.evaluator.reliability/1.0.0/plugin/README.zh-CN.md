# 停电保供与可靠性评价器（`ies.evaluator.reliability@1.0.0`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

后置突发停电保供与供能可靠性评价器（产出双语 `ies.evaluation-report@1.0.0`）。在严禁将停电时刻注入全局优化（防止完美预知提前偷充）的前提下，直接读取正常经济调度解在每个候选停电起点的真实前置电芯储能量（`k = 0` 取 `initial_soc * capacity_kwh`，`k >= 1` 取步末值 `stored_energy[k - 1]`），综合考虑 PCS 额定放电功率上限、放电效率及可选应急放电下限 `emergency_min_soc`，对全时域候选停电窗口执行精确步内连续时间积分扫描。

## 阶段契约

- **插件类型**：`evaluator`
- **消费契约**：`ies.engineering-solution@1.0.0`
- **产出契约**：`ies.evaluation-report@1.0.0`
- **声明指标**：
  - `worst_continuous_backup_hours`（`h`，最差连续可保障时长）
  - `worst_window_eue_kwh`（`kWh`，最不利窗口缺供电量）
  - `worst_outage_start_step`（`1`，最不利停电起点步号）
  - `compliant_window_share_pct`（`%`，达标停电窗口占比）
  - `routine_unserved_kwh`（`kWh`，常规调度未供电量）
  - `total_critical_demand_kwh`（`kWh`，关键负荷总需求电量）

## 可配置参数

| 参数名 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `critical_load_devices` | `array` | `[]` | 关键电负荷实例列表（`project_reference(device)` `load`）；留空且装配上下文存在时自动识别电力负荷 |
| `backup_storage_devices` | `array` | `[]` | 保供储能实例列表（`project_reference(device)` `storage`）；留空且装配上下文存在时仅自动识别具备未关闭（不在 `port_network.closed_ports` 中）电力 `out` 或 `bidirectional` 放电端口的储电设备（若显式指定已建但无开放电力放电口的储能，将明确报错快速失败） |
| `island_generation_devices` | `array` | `[]` | 可选孤岛可用电源/转换设备实例列表（抵减储能净放电需求） |
| `outage_duration_hours` | `number` | `2.0` | 目标停电保供窗口时长（小时，范围 `(0, 168]`） |
| `emergency_min_soc` | `number \| null` | `null` | 可选停电应急放电下限 SOC（`0..1`）；为空时回退至各储能设备自身 `min_soc` |
| `load_variable_ids` | `array` | `['electricity_in']` | 关键负荷已供功率变量标识 |
| `unserved_variable_ids` | `array` | `['unserved', 'unserved_power', 'curtailed_load']` | 关键负荷常规未供/削减功率变量标识 |
| `storage_energy_variable_ids` | `array` | `['stored_energy']` | 储能步末储能量变量标识 |
| `island_generation_variable_ids` | `array` | `['electric_out']` | 孤岛电源有功出力变量标识 |

## 严格校验与快速失败

- **关键负荷逐设备匹配**：基准解可行时，每一个已建关键电负荷设备（无论在 `critical_load_devices` 中显式指定还是自动识别）均须在解中至少匹配一条 `load_variable_ids` 已供功率序列（仅命中 `unserved_variable_ids` 不可替代负荷匹配，但匹配到的常规未供功率仍会累加至关键负荷总需求）；任一已建关键负荷未匹配时直接抛出 `ValueError`，严禁静默遗漏负荷。已匹配但全零的负荷序列、未配置关键负荷或无可行解时仍如实输出 `null` 停电保供指标。
- **保供储能放电功率与荷电量显式解析**：每个已建且正容量（`capacity_kwh > 0`）的保供储能设备，均须显式解析有限放电功率属性（`max_discharge_kw`、`rated_power_kw`、`discharge_power_kw`、`rated_discharge_power_kw` 或 `max_power_kw`，或唯一功率量纲建设尺度）及 `storage_energy_variable_ids` 对应的荷电量序列；无法识别或缺失放电功率属性时直接抛出 `ValueError`，绝不默认无限放电功率（未建或零容量储能按 `0.0 kW` 处理）。
