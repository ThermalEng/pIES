# 碳排放与绿电评价器（`ies.evaluator.carbon@1.0.0`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

面向工程运行期核算范围 1 直接排放、范围 2 间接排放与三项独立绿电比例指标的自描述评价器，输出双语 `ies.evaluation-report@1.0.0` 报告。

- **零配置外部购能边界自动归集**：默认自动识别装配中已建（`asset_origin == "existing"`）且绑定 `economics.energy_tariffs.<port>.direction == "purchase"` 的外部购能端口，按载体套用冻结官方参考因子归集电力、天然气（体积或热值）与外购热力排放，天然跳过内部转换与蓄能设备以防重计；若存在无内置因子的未知外购载体将显式报错，绝不静默计零。
- **类型化覆盖与剔除**：支持通过 `emission_bindings` 显式绑定常数或逐时动态（`dataset_column`）因子覆盖默认预设（例如将核电供汽或工业余热显式覆盖为 `zero_carbon_energy`），支持通过 `excluded_ports` 剔除化工原料气，支持按需开启 `allow_export_offset` 计算外送电/热碳抵扣（对外售端口显式绑定常数或动态因子时同样保留负向抵扣符号）。
- **严格区分三项绿电 KPI 与逐时同步边界**：独立计算「可再生占总供给比」（`renewable_supply_share_pct`）、「绿电自发自用率（分母含弃电）」（`green_self_consumption_rate_pct`）与「本地绿电占总用电比」（`green_demand_share_pct`，分母统一采用园区净用电总量 `Σ max(0, P_supply[t] - P_export[t])·Δt`，完整覆盖末端电负荷、热泵/冷机等电转换设备及储能净充放损耗，按能量守恒天然满足 `0%～100%` 而无需截断），分母为零时返回空值（`null`）。`renewable_devices` 留空时**仅**自动识别官方光伏/风电原型（`ies.device.pv`、`ies.device.wind_turbine`、`ies.device.solar_pv_sample`）或在节点 `extensions["ies.prototype_tags"]`（Copy-on-Drop 克隆原型时保留的标签）中带有 `renewable` 标签（大小写不敏感）的设备，其他 `generation` 设备（如柴油发电机、燃气内燃机/轮机）默认不计为可再生能源；在原型标签透传上线前创建的既有项目（历史快照保持只读）可通过 `renewable_devices` 显式指定。本地自发自用绿电采用逐时同步口径 `local_green_kw[t] = max(0, P_ren[t] - P_export[t])`，不追踪储能跨时间步充放电后的绿电再外送；若在有可再生能源发电时检测到非同步时段外送电，报告会在 `summary` 与独立披露表中给出双语提示，并在 `extensions["ies.green_accounting"]` 记录 `{method: "synchronous_stepwise", non_synchronous_export_detected, non_synchronous_export_kwh}`。
- **逐年排放明细**：按 `time_axis.annual_boundaries` 输出逐运营年范围 1 / 范围 2 / 总排放明细表及 `extensions["ies.annual_co2_tonnes"]`。

## 阶段契约

- **插件类型**：`evaluator`
- **消费契约**：`ies.engineering-solution@1.0.0`
- **产出契约**：`ies.evaluation-report@1.0.0`
- **声明指标**：`total_co2_tonnes`（`tCO2`）、`scope1_co2_tonnes`（`tCO2`）、`scope2_co2_tonnes`（`tCO2`）、`annual_avg_co2_tonnes`（`tCO2/a`）、`renewable_supply_share_pct`（`%`）、`green_self_consumption_rate_pct`（`%`）、`green_demand_share_pct`（`%`）、`total_renewable_kwh`（`kWh`）、`total_renewable_curtailment_kwh`（`kWh`）、`total_local_green_kwh`（`kWh`）、`total_demand_kwh`（`kWh`）
- **参考因子预设**：
  - `cn_grid_avg_2023`：`0.5306 kgCO2/kWh`（2023 全国平均，生态环境部/国家统计局 2025-12-31）
  - `cn_grid_excl_market_nonfossil_2023`：`0.6096 kgCO2/kWh`（2023 剔除市场化非化石电量）
  - `cn_grid_fossil_2023`：`0.8273 kgCO2/kWh`（2023 全国化石能源电力）
  - `natural_gas_cn_thermal`：`0.05554 tCO2/GJ`（发改办气候〔2015〕1722 号）
  - `natural_gas_ipcc`：`0.0561 tCO2/GJ`（2006 IPCC Vol. 2 Ch. 2 Table 2.2）
  - `natural_gas_cn_volume`：`2.162 kgCO2/m³`（发改办气候〔2015〕1722 号，38.931 MJ/Nm³）
  - `purchased_heat_fossil_default`：`0.11 tCO2/GJ`（发改环资〔2025〕910 号附件 4 化石外购热力缺省值；核电汽/余热须覆盖）
  - `zero_carbon_energy`：`0.0 tCO2/GJ`（零碳外购热/汽显式覆盖）

## 可配置参数

| 参数名 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `auto_collect_external_purchases` | `boolean` | `true` | 自动归集已建外部 `purchase` 购能端口 |
| `default_electricity_factor_preset` | `string` | `cn_grid_avg_2023` | 默认 2023 外购电力排放因子预设 |
| `default_gas_thermal_factor_preset` | `string` | `natural_gas_cn_thermal` | 按能量计量天然气默认热值因子预设 |
| `allow_export_offset` | `boolean` | `false` | 是否允许外部电/热 `sale` 端口抵扣范围 2 排放 |
| `emission_bindings` | `array` | `[]` | 显式端口因子绑定/覆盖 `{label?, scope?, port, factor}` |
| `excluded_ports` | `array` | `[]` | 排除自动归集端口（如原料用气） |
| `renewable_devices` | `array` | `[]` | 可再生能源发电设备覆盖列表（留空仅自动识别官方光伏/风电原型或 `extensions["ies.prototype_tags"]` 含 `renewable` 的设备） |
| `demand_devices` | `array` | `[]` | 末端电负荷设备覆盖列表（留空自动识别） |
| `grid_import_variable_ids` | `array` | `['electricity_import']` | 外购电功率变量标识 |
| `grid_export_variable_ids` | `array` | `['electricity_export']` | 上网售电功率变量标识 |
| `generation_variable_ids` | `array` | `['electric_out']` | 本地发电输出功率变量标识 |
| `curtailment_variable_ids` | `array` | `['curtailment']` | 可再生能源弃电功率变量标识 |
| `demand_variable_ids` | `array` | `['electricity_in']` | 末端电负荷功率变量标识 |
