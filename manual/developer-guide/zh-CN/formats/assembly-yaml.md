# 装配 YAML

> 契约标识：`ies.assembly`；目标 `schema_version`：`"1.0.0"`（`1.8.0` 生效目标契约）；推荐文件名：`<assembly-id>.assembly.yaml`

装配 YAML 描述完整可校验的系统建模、设备经济绑定与规划输入：项目计算基线、设备实例及其数据源与内聚经济配置（`economics`）、真实端口连接、对不可变地区通用有效财税快照（`EffectiveFinanceConfig`）的精确引用以及规划配置。它不包含计算器运行选项（`generator`/`solver`/精度等，归 `CalculationConfig`）、Shell 命令或宿主机路径。配套版本关系见[单一当前契约](../file-formats.md#单一当前契约与项目包依赖)。

## 最小结构示例

```yaml
schema: ies.assembly
schema_version: "1.0.0"

assembly:
  id: campus_demo
  name: 园区光储最小算例

project_baseline:
  resolution: 1h
  scenario_mode: single
  start_year: 2026

devices:
  grid:
    definition:
      id: ies.device.grid_connection
    asset_origin: existing
    properties:
      max_import_power_kw: {value: 5000, unit: kW}
      max_export_power_kw: {value: 2000, unit: kW}
    predefined_interfaces: {}
    economics:
      energy_tariffs:
        electricity_import:
          direction: purchase
          tax_category: power_trade
          pricing:
            kind: time_series
            mode: data_repeat
            path: data/campus_tou.price.csv
          max_capacity_charge:
            rate: {value: "33", unit: CNY/kW}
            tax_category: power_trade
        electricity_export:
          direction: sale
          tax_category: power_trade
          pricing:
            kind: constant
            value: {value: "0.4026", unit: CNY/kWh}
  battery_1:
    definition:
      id: ies.device.battery
    asset_origin: new
    properties:
      rated_capacity_kwh: {value: 2000, unit: kWh}
      rated_power_kw: {value: 1000, unit: kW}
    predefined_interfaces: {}
    economics:
      construction:
        tax_category: equip_10y
        fixed: {value: "0", unit: CNY}
        linear:
          - property: rated_capacity_kwh
            unit_cost: {value: "1360", unit: CNY/kWh}
      maintenance:
        - id: routine_fixed
          kind: annual_constant
          tax_category: om_service
          property: rated_capacity_kwh
          unit_cost: {value: "30", unit: CNY/kWh/a}
        - id: cell_replacement
          kind: annual_series
          tax_category: overhaul_10y
          property: rated_capacity_kwh
          schedule:
            "10": {value: "580", unit: CNY/kWh}
            "20": {value: "480", unit: CNY/kWh}
        - id: throughput_wear
          kind: interface_flow
          tax_category: om_service
          interface: electricity_out
          aggregation: integrate_positive
          unit_cost: {value: "0.02", unit: CNY/kWh}
  load:
    definition:
      id: ies.device.electric_load
    asset_origin: existing
    properties: {}
    predefined_interfaces:
      electricity_demand:
        mode: data_repeat
        path: data/campus_load.data.csv

connections:
  grid_to_load:
    from: grid.electricity_import
    to: load.electricity_in
  grid_to_bat:
    from: grid.electricity_import
    to: battery_1.electricity_in
  bat_to_load:
    from: battery_1.electricity_out
    to: load.electricity_in
  bat_to_grid:
    from: battery_1.electricity_out
    to: grid.electricity_export

finance:
  ref:
    kind: object                     # 或项目包内 relative_file
    object_id: "4444444444444444444444444444444444444444444444444444444444444444"
    media_type: application/yaml
  profile_id: cn-general-industrial

planning:
  objective:
    sense: maximize
    expression: "system.after_tax_npv"
  variables:
    bat_energy:
      device_ref: battery_1
      parameter: rated_capacity_kwh
      lower_bound: "0"
      upper_bound: "5000"
      unit: kWh
    bat_power:
      device_ref: battery_1
      parameter: rated_power_kw
      lower_bound: "0"
      upper_bound: "2500"
      unit: kW
  constraints:
    export_step_cap:
      type: step_relation
      references:
        boundary: {instance: grid, interface: electricity_export}
        discharge: {instance: battery_1, interface: electricity_out}
      expression: "boundary[t] <= discharge[t]"
      enabled: true

extensions: {}
```

## 顶层字段职责

| 字段 | 作用 |
|---|---|
| `assembly` | 稳定标识 `id` 与人类可读名称 `name` |
| `project_baseline` | 项目创建时固定的 `resolution`、`scenario_mode`（`single`）与公历 `start_year` |
| `devices` | 设备实例、引用设备类型、资产属性（`existing`/`new`）、技术属性覆盖、`predefined_interfaces` 来源绑定及内聚经济配置 `economics` |
| `connections` | 真实可连接 `<device>.<interface>` 之间的有向连接 |
| `system_equations` | 可选系统方程块映射，完整字段见[网络边界与系统方程](network-relations.md) |
| `finance` | 指向装配前由地区 `FinanceProfile` + 项目 `FinanceOverrides` 合并签发的 `EffectiveFinanceConfig` 精确引用 |
| `planning` | 优化目标、规划变量、可选 `construction_units` 与 `constraints` |
| `outputs.system_series` | 可选系统辅助输出序列选择列表，见[网络边界与系统方程](network-relations.md#保存冻结与公开输出) |
| `extensions` | 命名空间化扩展区 |

## 设备实例与预定义来源

- **实例规则**：`asset_origin` 必填 `existing`（已建设备）或 `new`（新建设备）；`properties` 仅可覆盖设备模型已声明的属性并保留显式单位；`blind` 接口不可连线或绑定来源。
- **预定义接口绑定**：设备的每个 `predefined` 槽必须在 `predefined_interfaces` 中恰好声明以下一种判别联合来源（`path` 为项目内相对 CSV 路径或数据集对象引用，`data_full` 的全运营期点数在任务提交边界核对）：
  - `{mode: constant, value}`
  - `{mode: data_repeat, path}`
  - `{mode: data_full, path}`
  - `{mode: data_predict, path, target_type}`

## 设备实例内聚经济配置 `economics`

设备的建设费、维护费与能源费统一在 `devices.<instance_id>.economics` 内声明（无任何费用的设备如纯负荷或无费管道可省略 `economics` 或写 `{}`），并按 `asset_origin` **严格二分**，不为复合场景开特例分支：

- **复合场景的抽象建模准则**：不突破 `existing` / `new` 费用二分边界。例如“新建增容变压器 + 外网购电”应拆为画布串联的 `新建变压器（new：承载建设费与维护费）` + `虚拟已建电源（existing：承载分时电价与最大容量费）`；“老锅炉替换”通过 `虚拟已建气源（existing：承载气价）` + `老锅炉（existing）` 与 `新建电锅炉（new）` 同母线并联竞争，或结合[评价范围与冻结基准](../contracts.md#评价范围与冻结基准)中的 `difference` 差额评价表达。单向计费接口保持非负物理流量约束（下界 $\ge 0$），不支持负流量单向计费。

### 已建与虚拟边界设备：`energy_tariffs` 与最大使用容量收费

`asset_origin: existing` 的实例**只有能源费（及可选按使用最大容量收费），禁止声明 `construction` 或 `maintenance`**。当项目存在无具体实体设备的外购或外售能源（如公共电网、市政天然气、园区蒸汽管网或第三方屋顶光伏购电边界）时，建立专门的**虚拟已建设备**（如 `ies.device.grid_connection` 或通用单向源/汇边界模型）承载外购和外售计费。

`economics.energy_tariffs` 为按本实例**单向非负时序接口 ID**（`type` 为 `in` 或 `out` 且有效下界 $\ge 0$；禁止绑定 `bidirectional`、`predefined`、`blind` 或标量属性）索引的映射，每项包含：

| 字段 | 必填 | 规则与语义 |
|---|---|---|
| `direction` | 是 | 会计结算方向：`purchase`（外购成本流出）或 `sale`（外售收入流入），与接口物理 `in`/`out` 独立显式声明，不互推 |
| `tax_category` | 是 | 引用 `EffectiveFinanceConfig.tax_categories` 中 `kind: operating` 的财税科目 ID（决定增值税率、可抵比例与所得税归集） |
| `pricing` | 是 | 能源单价定义，为下表四选一判别联合；单价量纲乘接口聚合能量量纲必须等于本币 `currency` |
| `aggregation` | 否 | 功率接口默认并固定使用 `integrate_positive`（按 `step_duration` 积分为能量）；区间能量接口使用 `sum_positive` |
| `max_capacity_charge` | 否 | 可选按自然月使用的最大功率收费 `{rate: Money, tax_category?: string}`；仅限功率量纲（如 `kW`）的非负单向接口，`rate` 单位为 `currency / power_unit`（如 `CNY/kW`，代表每公历自然月每单位峰值功率收费），省略 `tax_category` 时沿用本端口 `tax_category` |

#### 四类能源定价方式 `pricing`

| `pricing.kind` | 字段结构 | 计价语义 |
|---|---|---|
| `constant` | `{kind: "constant", value: {value, unit}}` | 全运营期恒定单价（允许正、零、负有限十进制数） |
| `time_series` | `{kind: "time_series", mode: "data_repeat"\|"data_full", ...}` + 来源引用（二选一：`{path}` 或 `{ref, series_meta}`） | 直接绑定到本设备端口的[价格序列 CSV](price-series-csv.md)（支持单日/单周/365 天平年循环 `data_repeat` 或全运营期 `data_full`，逐点与端口流量相乘积分；手写/项目包内使用相对路径 `path`，已持久化快照/草稿使用对象引用 `ref` 与必填 `series_meta: {resolution, point_count, unit}`） |
| `monthly_daily` | `{kind: "monthly_daily", months: {"1": <来源引用>, ..., "12": <来源引用>}}` | `"1"`～`"12"` 共 12 个字符串键必填，每月各自通过 `{path}` 或 `{ref, series_meta: {resolution, point_count, unit}}` 绑定一条完整日内分时曲线（`1h`/`30min`/`15min` 分别对应 `24`/`48`/`96` 点，多月可复用同一曲线对象，闰年 2 月 29 日复用 `"2"` 月曲线） |
| `monthly_tiered` | `{kind: "monthly_tiered", tiers: [{up_to, price}, ...]}` | **按公历自然月累计能量梯度（阶梯）计价**；每月月末累计量清零重计，`tiers` 至少 2 档，前序档位 `up_to: {value, unit}` 严格正数递增，末档 `up_to` 固定为 `null`（无上限），每档 `price: {value, unit}` 为该档区间边际单价 |

```yaml
# 分月日内分时价格（monthly_daily）示例（已持久化对象引用形态；手写文件每项可改写为 {path: data/summer_tou.price.csv}）
pricing:
  kind: monthly_daily
  months:
    "1":  {ref: "day-price-winter", series_meta: {resolution: 1h, point_count: 24, unit: CNY/kWh}}
    "2":  {ref: "day-price-winter", series_meta: {resolution: 1h, point_count: 24, unit: CNY/kWh}}
    "3":  {ref: "day-price-spring", series_meta: {resolution: 1h, point_count: 24, unit: CNY/kWh}}
    "4":  {ref: "day-price-spring", series_meta: {resolution: 1h, point_count: 24, unit: CNY/kWh}}
    "5":  {ref: "day-price-spring", series_meta: {resolution: 1h, point_count: 24, unit: CNY/kWh}}
    "6":  {ref: "day-price-summer", series_meta: {resolution: 1h, point_count: 24, unit: CNY/kWh}}
    "7":  {ref: "day-price-summer", series_meta: {resolution: 1h, point_count: 24, unit: CNY/kWh}}
    "8":  {ref: "day-price-summer", series_meta: {resolution: 1h, point_count: 24, unit: CNY/kWh}}
    "9":  {ref: "day-price-summer", series_meta: {resolution: 1h, point_count: 24, unit: CNY/kWh}}
    "10": {ref: "day-price-spring", series_meta: {resolution: 1h, point_count: 24, unit: CNY/kWh}}
    "11": {ref: "day-price-winter", series_meta: {resolution: 1h, point_count: 24, unit: CNY/kWh}}
    "12": {ref: "day-price-winter", series_meta: {resolution: 1h, point_count: 24, unit: CNY/kWh}}
```

```yaml
# 按公历自然月梯度计价示例
pricing:
  kind: monthly_tiered
  tiers:
    - up_to: {value: "100000", unit: kWh}
      price: {value: "0.62", unit: CNY/kWh}
    - up_to: {value: "300000", unit: kWh}
      price: {value: "0.75", unit: CNY/kWh}
    - up_to: null
      price: {value: "0.92", unit: CNY/kWh}
```

- **梯度计价凸性与求解性能提示规范**：
  - 当 `direction: purchase` 且各档 `price` 单调递增（或 `direction: sale` 且各档 `price` 单调递减）时，月度费用为凸分段线性成本（或凹收益），可在连续线性松弛下精确表达，不引入整数变量；
  - 当 `direction: purchase` 出现后档单价低于前档的**递减阶梯**（或 `direction: sale` 出现递增阶梯）时，属于**非凸分段线性计价**，生成器须按每个运营自然月引入分段激活二进制变量（需生成器声明 `finance.monthly_tiered_prices` 能力）；
  - 平台工程语义（`platform-semantics`）与前端梯度计价配置弹出说明必须显式提示：**递减购入（或递增外售）属于非凸计价，会破坏线性松弛紧度并极大减慢通用 MILP 求解速度，需要使用专用求解器**。

### 新建设备：`construction` 与混合 `maintenance`

`asset_origin: new` 的实例**只有建设费与维护费，禁止声明 `energy_tariffs`**。

#### 1. 建设费 `economics.construction`

| 字段 | 必填 | 规则与语义 |
|---|---|---|
| `tax_category` | 是 | 引用 `EffectiveFinanceConfig.tax_categories` 中 `kind: capital` 的资本化财税科目 ID（决定建设进项 VAT 税率、可抵比例、确认方式及折旧/期末残值回收规则） |
| `fixed` | 否 | 可选固定建设费 `{value, unit}`（单位须为项目 `currency`，省略等价于 `"0"`） |
| `linear` | 否 | `0..N` 项属性线性因子列表 `[{property, unit_cost: {value, unit}}]`，各项相加；`property` 须为本设备模型已声明的标量技术属性（被规划变量接管时自动绑定同一规划决策变量），`unit_cost` 量纲乘 `property` 量纲须等于 `currency` |

#### 2. 混合维护费 `economics.maintenance`

`economics.maintenance` 为有序列表（省略等价于 `[]`），各条目 `id` 在本设备实例内唯一（`lower_snake_case`，不含 `__`），支持以下**三种形态任意组合并逐项相加**，每项独立指定 `tax_category`（日常维保通常选 `kind: operating` 当期费用化科目；第 10、20 年换电芯等大修可直接选 `kind: capital` 资本化折旧科目）：

| `kind` | 必填字段 | 计算公式与时间口径 |
|---|---|---|
| `annual_constant` | `id, kind, tax_category, unit_cost` 及可选 `property` | **线性因子 × 年度常量**（若省略 `property` 则为固定年费，`unit_cost` 单位 `currency/year`；若指定标量 `property`，则每年费用为 $\text{property} \times \text{unit\_cost}$，单位匹配 `currency / property_unit / year`），在每个运营年 $j=1..N$ 发生（仅允许绑定 `operating` 费用化科目） |
| `annual_series` | `id, kind, tax_category, schedule` 及可选 `property` | **线性因子 × 运营年时间序列**；`schedule` 为非空稀疏或完整运营年映射 `{"1".."N": {value, unit}}`（键为正整数运营年十进制字符串 `"1"`..`"N"`，未列出的运营年为 `0`，如仅填 `"10"` 与 `"20"` 表达特定年份大修换件）。指定 `property` 时第 $j$ 个运营年费用为 $\text{property} \times \text{schedule}[j]$（单位 `currency / property_unit`），省略 `property` 时直接取本币确定金额（单位 `currency`）。支持绑定 `operating`（发生当年费用化）或 `capital`（发生后自下一运营年起按科目折旧年限资本化直线折旧） |
| `interface_flow` | `id, kind, tax_category, interface, aggregation, unit_cost` | **单向非负端口运行量 × 常量单价**（变动维护费）；`interface` 须为本实例非负单向 `in`/`out` 时序端口，`aggregation` 为 `integrate_positive` 或 `sum_positive`，逐运营期累计流量乘 `unit_cost`（仅允许绑定 `operating` 费用化科目） |

## 连接

`connections` 中的每项 `{from, to}` 连接两个真实端口 `<device-instance>.<interface-id>`：

- 按载体与连接的传递闭包形成理想公共母线，每条母线逐 `step` 满足流量守恒（`out` 供给为正、`in` 吸收为负、`bidirectional` 按有符号净供给计）。同一设备的不同端口不会自动短接。
- 连接双方必须载体相同、量纲兼容，禁止自环、重复边以及引用 `predefined` 或 `blind` 端口。
- 未参与任何连接的可连接端口作为独立关闭边界处理（流量约束为零），完整边界与分配规则见[端口级网络语义](../modules/assembly.md#端口级网络语义)与[完整网络边界](network-relations.md#完整网络边界)。

## 项目计算基线与财务引用

- **`project_baseline`**：`resolution` 须能整除一天；`start_year` 为公历运行起始年（闰年按公历推导，不设 `leap_year`），与财务口径基准年 `base_year` 相互独立；步长变量 `step_duration` 由 `resolution` 唯一推导。
- **`finance` 引用**：`assembly.finance` 仅保存对 `EffectiveFinanceConfig`（地区通用财税规则快照）的对象存储或相对路径引用及来源 `profile_id`，不在装配内联地区税制定义。

## 规划配置、财务标识符与约束

`planning.constraints.<id>` 支持标量财务/规划约束、`step_relation` 与 `amount_relation`，`enabled` 省略时为 `true`。

### 规划表达式中的财务分量标识符

全周期税后最优规划使用保留目标 `{sense: maximize, expression: system.after_tax_npv}`（仅用于完整目标表达式，详情见[规划目标与同源评价](../modules/finance.md#规划目标与同源评价)）。

普通财务标量表达式直接按设备实例与端口引用全运营期经济分量（`instance_id`、`interface_id` 与维护条目 `item_id` 均为不含 `__` 的 `lower_snake_case`）：

```text
新建设备建设总额：        <instance_id>__construction               (量纲: currency)
新建设备全期维护总额：    <instance_id>__maintenance                (量纲: currency)
新建设备单项维护全期额：  <instance_id>__maintenance__<item_id>     (量纲: currency)
已建设备端口能源购入额：  <instance_id>__<interface_id>__energy_purchase       (量纲: currency)
已建设备端口能源外售额：  <instance_id>__<interface_id>__energy_sale           (量纲: currency)
已建设备端口最大容量费：  <instance_id>__<interface_id>__max_capacity_charge   (量纲: currency)
```

- **符号与后缀匹配**：端口能源计费分量的后缀必须与该端口 `energy_tariffs.<interface_id>.direction`（`purchase|sale`）严格一致；其中 `purchase` 分量记账为 `+raw_charge`，`sale` 分量记账为 `-raw_charge`（正售电价下自身为负），因此最小化成本表达式中统一采用加法汇总。
- **严格二分边界**：`existing` 实例不产生也不允许引用 `__construction` 或 `__maintenance` 分量；`new` 实例不产生也不允许引用 `__energy_*` 或 `__max_capacity_charge` 分量。
- **量纲统一**：上述全周期汇总标识符统一折算为项目 `currency`（其中 `annual_constant` 维护项已在全运营期 $N$ 年上求和为本币总额），有维度常量须带单位（如 `900000 CNY`），无量纲权重可写裸数字（如 `0.5`）。

## 逐步技术约束

跨实例的端口逐步技术关系在 `planning.constraints.<id>` 中声明 `type: step_relation`：

| 字段 | 语义 |
|---|---|
| `type` | 固定为 `step_relation` |
| `references` | 必填非空映射，局部别名 → `{instance, interface}`（限非标量可连接端口） |
| `expression` | 必填仿射关系式（`==` / `<=` / `>=`），端口量以 `别名[t]` 引用，规划变量无下标，允许带单位常量与 `step_duration` |
| `enabled` | 布尔值，省略为 `true`；`false` 保留定义但不施加约束 |

启用后在完整运营期每一步 `t` 施加约束（不包含跨步状态索引，也不表达来源隔离；需要局部辅助变量或来源账户时应使用 `system_equations`）。要求生成器具备 `technical.step_constraints` 能力。

## 金额引用约束

`planning.constraints.<id>` 可声明无步索引的标量金额关系 `type: amount_relation`，将明确期间的命名金额或冻结基准绑定到本条局部别名：

| 字段 | 语义 |
|---|---|
| `type` | 固定为 `amount_relation` |
| `references` | 局部别名 → `{kind: amount, id, period}` 或 `{kind: baseline, id, period}` |
| `expression` | 消费局部别名与带单位常数的仿射 `==` / `<=` / `>=` 表达式 |
| `enabled` | 布尔值，省略为 `true` |

`period` 仅允许 `scalar`、固定 `financial_year`/`tax_month`、`year_months` 与 `range`（禁止 `current`），比较双方必须同为本币金额或同量纲费率。示例：

```yaml
planning:
  constraints:
    spend_cap:
      type: amount_relation
      references:
        spend: {kind: amount, id: additional_spend, period: {kind: financial_year, year: 2}}
        budget: {kind: baseline, id: budget_limit, period: {kind: financial_year, year: 2}}
      expression: "spend <= budget"
      enabled: true
```

启用该约束要求生成器具备 `finance.amount_constraints` 及对应来源能力。

## 建设激活目标语义

新建设备的建设选择与多规模联动在 `planning.construction_units` 中显式声明（省略等价于 `{}`，不从正固定费或零容量下界隐式推导选建开关）：

| 字段 | 规则 |
|---|---|
| `construction_units.<unit_id>` | 建设单元稳定局部 ID |
| `device_ref` | 必填，指向一个 `asset_origin: new` 的装配实例（单实例最多归属一个建设单元） |
| `mode` | 必填：`mandatory`（必建，状态恒为 `1`）或 `optional`（可选建，二元决策 `z ∈ {0, 1}`） |
| `scales.<var_id>.active_lower_bound` | 非负十进制字符串（省略 `"0"`），仅激活时生效的最小规模 |
| `scales.<var_id>.active_upper_bound` | 非负十进制字符串或 `null`（省略为 `null`） |

`optional` 单元未激活时（`z = 0`）关联规划变量归零，激活时（`z = 1`）满足活动区间并始终与无条件 `lower_bound`/`upper_bound` 及模型有效域取交集；需要活动上界时由[统一上下界](../modules/generators.md#统一上下界)推导。示例：

```yaml
planning:
  construction_units:
    storage_build:
      device_ref: battery_1
      mode: optional
      scales:
        bat_energy: {active_lower_bound: "100", active_upper_bound: null}
        bat_power: {active_lower_bound: "50", active_upper_bound: null}
```

### 费用发生条件

当某个 `asset_origin: new` 实例关联了 `mode: optional` 的建设单元时：

- 与规划规模属性或运行端口成正比的 `linear` 建设费与带 `property`/`interface` 的维护项在 `z = 0` 时随规模/流量自然归零；
- 该实例的固定建设费（`construction.fixed`）及省略 `property` 的纯固定维护项默认随所属建设单元激活开关 `z` 同步触发（`z = 0` 时不发生固定建设与固定维护支出）；若确需无论选建与否均发生的兜底固定成本，可在条目上显式设置 `occurrence: always`（默认 `when_built`）。

## 校验流程与 `ValidatedAssemblyArtifact`

1. **四阶段校验**：按 `结构校验 → 模型与数据校验 → 图与系统校验 → 实例经济二分、财税科目引用与规划完整性校验` 顺序执行，任一阻断错误均不签发产物。
2. **不可变输出二件套**：规范化装配文本（字段稳定排序、剥离非语义空白、固定资源引用，规范算法标识 `ies.assembly.canonical@1.0.0`）与零阻断校验回执共同构成 `ValidatedAssemblyArtifact`，作为下游计算生成器的唯一输入凭证。
