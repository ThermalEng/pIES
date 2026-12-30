# 标准建模配方（零改码）

本章汇总 6 套**无需修改平台代码**即可在当前界面与 YAML 配置中直接复现的园区综合能源标准建模配方（配方 0、1、3、4、5、6）。每套配方均遵循设备资产二分边界（`existing` / `new`）、冻结财务契约（`ies.finance-overrides@1.0.0`）与公开规划约束契约。

> **关于配方 2（工商业两部制合同需量宽限带与 1192 号文接网容量折算）**：配方 2（基于发改办价格〔2016〕1583 号 105% 合同需量宽限带“固定月度保底 + 并联双并网通道”，以及发改价格〔2025〕1192 号接网容量折算公式比选）随公开**示范包 1**（`park-demand-15min-tariff.zip`）一并交付。示范包 1 内置可切换的项目版本，用于对比 105% 宽限带、零宽限合同需量、实际最大需量以及配变/1192 号文接网容量折算等计费模式；由于项目时间分辨率创建后不可变更，如需对比 `15min` 与 `1h` 粒度的需量费差异，请另建一个 `1h` 分辨率的项目进行对照。

---

## 配方速查表

| 配方编号 | 典型工程场景 | 核心机制与关键入口 | 常见防错要点 |
|---|---|---|---|
| **配方 0** | 存量已建设备保留运行并计变动运维费 | `FinanceOverrides`（`axis: tax_month` 的 `amounts` + `om_service` `cash_movements`） | 保持 `existing` 设备 `maintenance[]` 为空，严禁打破资产二分 |
| **配方 1** | 固定装机压力复算与保投资 N-1 单机退出 | 应用方案并勾选「同时锁定规划装机与建设状态」+ 故障窗口 `available[t] = 0` + 分级可削减负荷 | 严禁清空 `planning.variables`、删除费用/建设单元或把故障机组容量改为 `0` |
| **配方 2** | 合同需量 105% 宽限带、配变容量费与 1192 折算 | 随公开示范包 1 交付（固定保底月费 + 并联免罚/双倍惩罚通道） | 超限通道 `max_import_power_kw` 不可留 `null`，严禁在 100%～105% 宽限带多收罚金 |
| **配方 3** | 已知投运年份的分期扩建与财税时点对齐 | `predefined` 接口 `available` + `headroom[t]` + `FinanceOverrides`（`assets.available_from`） | 清空二期节点内置 `construction[]`；`cit_included: false` 与 `salvage_recovery: true` 均位于 `tax_categories` 下 |
| **配方 4** | 光伏组件逐年衰减与交直流容配比削峰 | `naive@2.0.0` 周期倍率或 `formula@1.0.0`（互斥）+ 节点 `ac_inverter_kw` 上限 | 两种衰减方式严格择一，严禁叠加重复折减；削顶电量自动进入 `curtailment[t]` |
| **配方 5** | 共享屋顶/用地面积、固定规格选建与全期累计 | `scalar_relation`（带完整复合单位）+ `optional` `construction_units` + `system_equations` | `scalar_relation` 系数必须显式带复合单位字面量，防止触发 `ASM-PLAN-002` |
| **配方 6** | 多用户绿电直连、共享储能防洗绿与分户账单 | `system_equations` 分源账本 + `ies.evaluator.multi_tenant_ledger@1.0.0` | 期初电芯存量一律归非绿网电；年度达标以选定出库规则（默认 Pro-rata）连续结转复核值为准 |

---

## 配方 0：存量已建设备保留运行（含变动运维费）

### 开始前条件
- 项目中存在 `asset_origin: existing` 的存量锅炉、冷机或燃机，需要在保留运行（主供或备用）时计入按出力发生的耗材、水处理或检修变动运维费（例如 `0.015 CNY/kWh`）。
- 已选定地区通用财务预设（例如 `cn-general-industrial`），并确认其中的 `om_service` 经营科目。

### 操作步骤
1. 在**系统建模**中保留该存量设备的 `asset_origin: existing`，**保持 `maintenance[]` 为空**（严禁在已建设备上声明 `construction[]` 或 `maintenance[]`）。
2. 打开**财务配置 → 项目覆盖（YAML）**，添加按税务月汇总设备正向出力的命名金额（`amounts`），以及引用 `om_service` 科目的流出项（`cash_movements`）：

```yaml
amounts:
  existing_boiler_var_om:
    unit: CNY
    axis: tax_month
    constant: {value: "0", unit: CNY}
    terms:
      heat_flow:
        coefficient: {value: "0.015", unit: CNY/kWh}
        source:
          kind: device_flow
          instance: boiler_existing
          interface: heat_out
          aggregation: integrate_positive
          period: {kind: current}

cash_movements:
  existing_boiler_om_cf:
    amount: {kind: amount, id: existing_boiler_var_om, period: {kind: current}}
    direction: outflow
    tax_category: om_service
    # 按 10 年运营期（建设期 K=0）取税务月 1..120；若建设期 K=1 则完整运营期为 13..132
    recognition: {kind: each, axis: tax_month, first: 1, last: 120}
    payments:
      - {offset: 0, ratio: "1"}
```

3. 保存项目覆盖并核对只读**有效财务配置**。
4. 在**规划配置**中选择最大化 `system.after_tax_npv`，提交求解。

### 预期结果与核对要点
- 变动运维费按月度正向出力自动进入同次 MILP 优化目标、增值税进项抵扣池与企业所得税税前扣除链。
- 在**结果与导出 → 过程与税务**的命名金额（`amounts`）与收付发生项（`cash_movements`）明细中，可逐月核对存量设备变动运维金额。
- 严格维护了 `existing` / `new` 设备经济二分边界，不影响既有设备模型与历史版本。

---

## 配方 1：固定装机压力复算与保投资 N-1 单机退出

### 开始前条件
- 已有一个已完成且具备可行解的基准定容任务（例如 3 台各 `5.0 MW` 锅炉满足正常 `12.0 MW` 负荷）。
- 需要验证同一套已选建投资方案在**慢招商低负荷、极端气象**或**最大单机故障检修退出（N-1）**下的真实缺供与现金流表现。

### 操作步骤
1. 在基准任务的**结果与导出**页，点击规划解参数预览旁的**应用方案**。
2. 在确认弹窗中勾选**同时锁定规划装机与建设状态**并确认。系统将从基准任务快照对应的项目版本派生一个新版本，并自动执行以下操作（**完整保留全部设备节点、`construction[]` / `maintenance[]` 经济条目与已有 `amount_relation` / `amounts` 引用**）：
   - 将全部 `planning.variables.<id>` 的 `lower_bound` 与 `upper_bound` 同时锁死为基准最优值（未选建候选锁为 `0`）；
   - 将基准解中已选建的 `optional` 建设单元固定为 `mode: mandatory`（锁定 $z = 1$），未选建的 `optional` 建设单元固定为 `mode: excluded`（锁定 $z = 0$）。
3. **克隆项目**（或在派生版本上）构造压力工况：
   - **慢招商/极端天气复算**：仅替换负荷或气象驱动数据集为低负荷或极端天气序列，保持锁定的容量与建设状态不变。
   - **N-1 单机退出校核**：**保留故障机组的装机容量、CAPEX 与固定年运维费不变**，仅将其可用率掩码 `available[t]` 在故障时段（或全期）设为 `0`；若需要量化缺供功率与缺供电量而非直接报 `infeasible`，请使用带 `unserved` 松弛变量的分级可削减负荷原型（并确保失负荷惩罚单价显著高于常规供能边际成本，防止经济性主动削负荷干扰物理缺口读数）。
4. 重新提交任务并对比压力工况与基准工况的现金流及缺供指标。

### 预期结果与防错提示
- 正常 N-1 示例（3 × `5.0 MW` 炉供 `12.0 MW` 负荷，停 1 台炉）：使用硬负荷时报 `infeasible`；使用分级可削减负荷时精确报 **`2.0 MW`** 缺口，且总建设投资额与正常工况完全一致。
- **严禁做法**：
  - 严禁清空全部 `planning.variables`（会触发 `ASM-SYN-004` / `empty_variables`）。
  - 严禁只锁 `construction_units` 活动界而保留规划变量下界为 `0`（低负荷下求解器可能令二元开关 $z=0$ 反悔不建）。
  - 严禁通过删除 `construction_units` 或把故障机组容量改成 `0` 来模拟停机（会连带抹除投资账单或破坏跨设备投资预算约束引用）。

---

## 配方 3：已知投运年份的分期扩建与财税时点对齐

### 开始前条件
- 园区二期能源站或扩建机组确定在第 $m$ 运营年（例如第 4 运营年，对应运营年序列从 `1` 开始计）投运。
- 已知项目运营期总年数 $N$ 与建设期 $K$（例如 $N = 10$，$K = 1$）。

### 操作步骤
1. 在**系统建模**的二期自包含设备节点上，内联增加 `predefined` 接口 `available`（单位 `"1"`，第 $1 \dots m-1$ 运营年取值 `0`，第 $m \dots N$ 运营年取值 `1`），并添加非负余量变量约束，切断投运前的幽灵出力：

```text
headroom[t] = rated_capacity * available[t] - output[t]
```

2. **清空该二期节点内置的 `economics.construction: []` 与投运前 `maintenance[]`**，避免按默认规则在第 1 年提前计提折旧和固定运维。
3. 打开**财务配置 → 项目覆盖（YAML）**，按实际建设付款期、折旧起提年 `available_from: m` 与运营期维护时段精确对齐：
   - **建设付款科目（`operating` 科目）**：在 `tax_categories` 下声明专用付款科目并设置 `cit_included: false`，防止建设支出与后续折旧发生双重税前扣除（**注意：`cit_included` 必须写在 `tax_categories.<cat_id>` 下，不可写在 `cash_movements.<id>` 下**）。
   - **资本化折旧科目（`capital` 科目）**：在 `tax_categories.<cat_id>.depreciation` 下设置直线折旧参数与 `salvage_recovery: true`（**注意：`salvage_recovery` 必须写在 `tax_categories.<cat_id>.depreciation` 下，不可写在 `assets.<asset_id>` 下**）。
   - **组合资产 `assets.<asset_id>`**：设置 `available_from: m`，指向上述资本化折旧科目。

```yaml
tax_categories:
  capex_non_cit:
    kind: operating
    display_name: "分期建设付款（资本化非费用化）"
    vat_rate: {value: "0.13", unit: "1"}
    deductible_ratio: {value: "1", unit: "1"}
    credit_pool: main_pool
    cit_included: false
  equip_capex:
    kind: capital
    display_name: "设备 10 年直线折旧（含期末残值回收）"
    vat_rate: {value: "0.13", unit: "1"}
    deductible_ratio: {value: "1", unit: "1"}
    credit_pool: main_pool
    depreciation:
      method: straight_line
      life_years: 10
      residual_ratio: {value: "0.05", unit: "1"}
      salvage_recovery: true

amounts:
  p2_boiler_capex:
    unit: CNY
    axis: scalar
    constant: {value: "0", unit: CNY}
    terms:
      rated_capex:
        coefficient: {value: "226", unit: CNY/kW}
        source:
          kind: device_property
          instance: boiler_p2
          property: rated_heat_kw
  p2_boiler_fixed_om:
    unit: CNY
    axis: financial_year
    constant: {value: "60000", unit: CNY}
    terms: {}

cash_movements:
  p2_boiler_capex_cf:
    amount: {kind: amount, id: p2_boiler_capex, period: {kind: scalar}}
    direction: outflow
    tax_category: capex_non_cit
    recognition: {kind: at, at: {kind: financial_year, year: 4}}
    payments:
      - {offset: 0, ratio: "1"}
  p2_boiler_fixed_om_cf:
    amount: {kind: amount, id: p2_boiler_fixed_om, period: {kind: current}}
    direction: outflow
    tax_category: om_service
    # 建设期 K=1、运营期 N=10 时，第 j 运营年对应财务年度 K+j，故第 4～10 运营年对应财务年度 5..11
    recognition: {kind: each, axis: financial_year, first: 5, last: 11}
    payments:
      - {offset: 0, ratio: "1"}

assets:
  boiler_p2_asset:
    tax_category: equip_capex
    basis_from:
      kind: movement
      id: p2_boiler_capex_cf
      basis: net_basis
      period: {kind: financial_year, year: 4}
    capitalized_at: {kind: financial_year, year: 4}
    available_from: 4
```

*(示例采用与示范包 2 `park-phased-steam-n1.zip` 一致的 `ies.finance-overrides@1.0.0` 契约，完整字段说明见[命名金额、支付与资产](../../developer-guide/zh-CN/formats/finance-relations.md)。其中 `axis` 仅支持 `scalar`、`financial_year` 与 `tax_month`；`assets` 通过 `basis_from` 引用 `cash_movements` 的 `net_basis` 并显式声明 `capitalized_at` 与 `available_from`。)*

### 预期结果与手算核对参考
以 10 年运营期（$K=1$，第 $j$ 运营年对应财务年度 $K+j$）、不含税资本化净额 `1,000,000 CNY`、第 4 运营年投运（`available_from: 4`，建设付款及资本化在财务年度 `4`，固定运维在财务年度 `5..11`）、`equip_capex`（10 年直线折旧、残值率 `5%`、`salvage_recovery: true`）为例：
- 第 1～3 运营年：二期设备每步出力严格为 `0`，固定运维与折旧均为 `0`。
- 第 4～10 运营年（共 7 个计提年）：每年折旧精确为 $(1{,}000{,}000 - 50{,}000) / 10 = \mathbf{95{,}000\text{ CNY/a}}$。
- 第 10 运营年末（`CF[E]`）：自动回收尚未折旧完毕的剩余账面净值 $1{,}000{,}000 - 7 \times 95{,}000 = \mathbf{335{,}000\text{ CNY}}$。

---

## 配方 4：光伏逐年衰减与交直流容配比逆变器削峰

### 开始前条件
- 已准备光伏标幺出力原始序列（典型年 8,760 点 `data_raw`，或全运营期未衰减序列）。
- 需要同时考虑 20～25 年组件逐年衰减与 `1.2 ~ 1.4` 交直流容配比（直流组件规模 `installed_capacity_kwp` 与交流逆变器上限 `ac_inverter_kw`）。

### 操作步骤
1. **选择唯一一种衰减展开方式（严格互斥，严禁叠加重复衰减）**：
   - **情况 A：原始输入为 365 天（8,760 点）典型年 `data_raw`**：在**数据管理 → 生成数据序列**中选择 `ies.data_generator.naive@2.0.0`，开启 `enable_periodic_growth: true`、`growth_period: "year"`、`period_multiplier: 0.996`（对应年衰减 `0.4%`），一步生成包含逐年衰减的 `data_full` 序列。
   - **情况 B：原始输入已为全运营期长度未衰减序列**：使用 `ies.data_generator.formula@1.0.0` 按运营年乘以衰减系数公式生成衰减后序列。
2. **在系统建模中配置交直流逆变器上限**：
   - 在项目光伏自包含设备节点中新增规划属性 `ac_inverter_kw`（单位 `kW`，并按需在 `economics.construction[]` 中为其配置逆变器造价项）。
   - 将 `electric_out` 端口的 `valid_range.maximum` 设为 `{property_ref: ac_inverter_kw}`。
3. 在**规划配置**中同时将 `installed_capacity_kwp` 与 `ac_inverter_kw` 纳入优化变量。

### 预期结果
- 光伏交流侧输出受 `ac_inverter_kw` 限制，超出逆变器容量的直流可用发电量自动计入光伏内部变量 `curtailment[t]`（弃光量）。
- 在**结果与导出 → 工程与曲线**中可查看逐年衰减后的实际出力与 `curtailment[t]` 削顶曲线。

---

## 配方 5：共享屋顶/用地面积、固定规格选建与全期累计总量

### 开始前条件
- 多台设备竞争同一屋顶或工业用地面积，或需在少量标准规格机型中离散选建，或需限制全周期累计购气/补贴总量。

### 操作步骤
1. **跨设备共享屋顶/用地面积（`scalar_relation`）**：
   - 在**规划配置**中添加 `type: scalar_relation` 约束。**所有系数必须带完整复合单位字面量**以通过量纲校验（省略单位会导致功率与能量直接相加并触发 `ASM-PLAN-002`）：

```yaml
constraints:
  shared_roof_area:
    type: scalar_relation
    enabled: true
    expression: "pv_kwp * 8.5 m²/kW + ess_kwh * 1.2 m²/kWh <= 20000 m²"
```

2. **2～4 台标准规格固定机型离散选建**：
   - 复制对应数量的候选设备实例，在 `planning.construction_units` 中设为 `mode: optional`，并将每个候选的 `active_lower_bound` 与 `active_upper_bound` 同时固定为该机型单台额定容量。
3. **跨全期单调累计上限**：
   - 使用带初值 `0` 的 `system_equations` 状态变量递推累加目标流量或金额。
   - **提示**：若需按**每个自然运营年或每个税务月独立归零考核**（例如年度碳排上限、年度绿电比例、年度燃气照付不议），请改用 `period_relation` 约束（参见[计算配置](calculation-configuration.md#二规划配置与系统技术方程)）。

### 预期结果
- 共享面积、离散机型选建与全期累计上限均参与同次 MILP 优化；在**结果与导出 → 总览**中可核对各候选单元的 `built` 激活状态及规划变量是否触及边界。

---

## 配方 6：多用户绿电直连、共享储能防洗绿与 688 号文分户账单

### 开始前条件
- 两家及以上园区法人用户共用本地光伏、公共电网（及可选外购绿电）与同一套物理电池储能（推荐使用双单向端口的 `ies.device.battery@r5`）。
- 需要满足发改价格〔2025〕1192 号文 / 发改能源〔2026〕688 号文的多用户绿电直连物理比例与分时溯源要求：自发自用占总可用发电量 $\ge 60\%$、并网型年上网电量 $\le 20\%$；**绿电占总用电量比例**须区分**基础门槛档 `30%`**（1192 号文 / 688 号文基础要求）与 **2030 年前增强目标档 `35%`**（示范包 3 `park-multi-tenant-green.zip` 选用 `35%` 作为建模目标）。

### 核心记账规则与操作步骤
1. **期初库存归属（零洗绿初始化）**：
   - 物理电池在 $t=0$ 前的期初储能量 $E_{\text{init}} = \text{initial\_soc} \cdot E_{\text{nom}}$ 一律全额记入**普通网电/非绿期初库存**（$E_{\text{grid,init}} = E_{\text{init}}$）。
   - 本地自产绿电期初库存固定为 $E_{\text{pv,init}} = 0$（若有外购绿电来源，单独建账且 $E_{\text{ext\_green,init}} = 0$，严禁与本地自产绿电混同）。
2. **线性分源库存模型（`system_equations`）**：
   - 在**规划配置 → 系统技术方程**中将充放电功率按来源拆分（$\sum_s P_{\text{ch},s}[t] = P_{\text{ch}}[t]$，$\sum_s P_{\text{dis},s}[t] = P_{\text{dis}}[t]$），并建立非负电芯分源库存递推：
     $$E_s[t] = E_s[t-1] + \left(\eta_c P_{\text{ch},s}[t] - P_{\text{dis},s}[t] / \eta_d\right)\Delta t \ge 0,\quad \sum_s E_s[t] = E[t]$$
   - 经 `outputs.system_series` 导出各来源库存与充放电序列。
   - **关键口径说明**：线性分源模型仅给出满足库存非负约束的允许分源范围（求解器可在多步间自由分配来源），不等价于按步初比例出库或贪心优先出库。
3. **配合 `period_relation` 施加逐年 688 号文比例硬约束**：
   - 在**规划配置**中添加 `scope: each_operation_year` 的 `period_relation` 约束，分别约束年自发自用比例、年绿电占总用电比与年上网比例。
4. **启用 `ies.evaluator.multi_tenant_ledger@1.0.0` 执行确定性出账与年末结转审计**：
   - 在**计算配置**的并联评价器 `evaluators[]` 中添加 `ies.evaluator.multi_tenant_ledger@1.0.0`，绑定各户负荷、光伏、电网与共享储能。
   - **可选对照映射 `solver_source_split`**：若需在年度对账表中并列对照线性 MILP `system_equations` 导出的分源结果，可在评价器 `parameters.solver_source_split`（默认 `{}`，各字段默认为 `null`）中指定 `solution.system_series` 的序列键名（支持键名或 `block.variable`）：
     - `direct_green_series`：本地直供绿电功率/电量序列
     - `storage_green_discharge_series`：共享储能绿电放电序列
     - `storage_green_charge_series`：共享储能绿电充电序列
     - `storage_green_soc_series`：共享储能绿电分源库存（SOC/能量）序列
     - 留空时求解器对照列输出 `null`，不影响确定性出账与逐年合规复核；若显式指定了不存在的键名，评价器会直接报错。
   - **默认出库规则（Pro-rata SOC pooling）**：混合库存放电按当步步初各来源库存占比同比例出库；另有可选 `green_priority` 模式，仅用于在固定步初分源库存与物理调度后展示该单步最多可交付的本地绿电量（不承诺跨年多期与线性规划解一一对齐）。
   - **分户认领规则**：依据 688 号文默认按各法人当步实际用电量占园区总用电比例 $L_u[t] / \sum_v L_v[t]$ 认领。

### 预期结果与核对要点
- **并列对账**：评价报告分别列示**求解器线性分源结果**与**选定出库规则（默认 Pro-rata）连续结转复核结果**，并并列输出项目物理自发自用量、各法人到户交付绿电量、储能充放损耗与年初/年末分源库存结转差 $\Delta E_{s,y}$（严禁充入与放出重复相加）。
- **基准手算示例**：
  - 期初半电（记为非绿网电）且仅由网电充电时，两户认领的本地自产绿电精确为 **`0.0 MWh`**。
  - 纯光伏子算例（`initial_soc = 0`，`min_soc = 0`，期末排空）：光伏充入 `10.0 MWh`、充放单程效率各 `90%` 时，交付绿电总和精确为 **`8.1 MWh`**（损耗 `1.9 MWh`）。
  - 混合库存年末最后一步放电前光伏与网电各 `1.0 MWh`（`min_soc = 0`，$\eta_d = 90\%$），放出交流电 `0.90 MWh` 且户 1/户 2 负荷为 `0.60 / 0.30 MWh` 时：默认 Pro-rata 输出到户绿电 **`0.45 MWh`**（户 1 为 `0.30 MWh`，户 2 为 `0.15 MWh`）并结转光伏库存 **`0.50 MWh`**；对照 `green_priority` 当步最多可交付 `0.90 MWh`（结转 `0.00 MWh`）。
- **合规判定**：逐年达标严格以**选定出库规则连续结转复核值**判定。若某方案在该规则复核下未达标，报告会显式标红告警该方案未通过（不得凭线性分源可行解冒充达标；该告警仅说明当前方案未通过，不代表整个规划问题无解）。
- 园区合并口径下各户绿电与总用电之和精确对齐园区总表，内部结算抵销差额为 **`0.00`**。

返回[使用者指南导航](README.md)或继续阅读[计算配置](calculation-configuration.md)。
