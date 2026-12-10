# 财务 YAML 契约

> 契约标识：`ies.finance-profile`、`ies.finance-overrides`、`ies.effective-finance-config`；目标 `schema_version`：`"1.0.0"`（`1.8.0` 生效目标契约）；项目包推荐文件名：`finance_profile.yaml`、`finance_overrides.yaml`、`effective_finance.yaml`

本页是财务三件套（地区通用财税画像 `FinanceProfile`、项目稀疏覆盖 `FinanceOverrides` 与确定性合并快照 `EffectiveFinanceConfig`）的唯一字段级正文。整体财务边界与规划/评价规则见[财务计算](../modules/finance.md)，配套版本规则见[单一当前契约](../file-formats.md#单一当前契约与项目包依赖)。

```text
FinanceProfile（地区通用财税画像，可人工以 YAML 编写）
FinanceOverrides（项目级稀疏覆盖，可人工以 YAML 编写，无特殊覆盖时为空覆盖）
        │
        ▼ 确定性合并 + 领域引用校验
EffectiveFinanceConfig（不可变地区财税快照，禁止人工编写）
        │
        ▼ 精确引用（设备具体造价、维护费与端口能源价格均在装配设备实例 economics 内声明）
assembly / computation / 项目包
```

- **职责边界（`1.8.0`）**：财务三件套**仅承载地区通用的财税会计处理规则与可选项目级全局收付扩展**，不再包含任何具体设备的建设/运维单价目录（原 `finance_types`）、能源价格目录（原 `energy_prices`）或需量费率目录（原 `demand_charges`）——这些工程报价与价格曲线全部归属[装配 YAML](assembly-yaml.md#设备实例内聚经济配置-economics) 的具体设备实例。Web 前端财务配置页统一采用 **YAML 文本编辑与只读展示**（解析器兼容直接粘贴 JSON）。
- **金额与比例原子**：所有货币金额与比例均写作 `{value, unit}`，`value` 为十进制定点字符串（禁止 `float`、`NaN`/`Infinity`、`null`），比例单位为 `"1"`（取值范围 `0..1`），货币单位来自公共单位词汇。
- **独立溯源原则**：财务配置随项目包迁移时，导入阶段须根据包内原始 `FinanceProfile` 与 `FinanceOverrides` 重新合并校验财务快照。

## 标准财税与折旧科目字典 `tax_categories`

`tax_categories` 是连接**装配设备实例上的具体费用**与**地区通用税制/折旧政策**的唯一桥梁。设备上的每笔建设费、维护费、能源购售费、最大容量费（以及可选具名收付 `cash_movements`）均通过 `tax_category` 引用此处声明的科目 ID（`lower_snake_case`），按 `kind` 分为两类判别联合：

| `kind` | 适用设备费用项 | 必填字段与核算语义 |
|---|---|---|
| `operating` | 已建设备端口 `energy_tariffs` / `max_capacity_charge`、新建设备日常或费用化 `maintenance`、经营类 `cash_movements` | `{kind: "operating", display_name, vat_rate, deductible_ratio, credit_pool, cit_included}`：<br>• 当费用为支出（`purchase` / 维护 / 流出）时，按 `vat_rate` 与 `deductible_ratio` 拆出可抵进项税额在发生当月送入 `credit_pool`（`credit_pool: null` 时不计增值税进项），`cit_included: true` 时按剔除可抵进项后的净成本计入当年企业所得税税前扣除；<br>• 当费用为收入（`sale` / 流入）时，按 `vat_rate` 拆出销项税额在发生当月送入 `credit_pool`（此时 `deductible_ratio` 固定省略或为 `"1"`），`cit_included: true` 时按不含销项税的净收入计入当年企业所得税应税收入。 |
| `capital` | 新建设备 `construction`、新建设备资本化大修 `maintenance`（限 `kind: annual_series`） | `{kind: "capital", display_name, vat_rate, deductible_ratio, credit_pool, vat_confirmation, depreciation}`：<br>• 按 `vat_rate` 与 `deductible_ratio` 拆出可抵进项税额，按 `vat_confirmation`（`{method: "payment_period"}` 随建设/大修付款期确认，或 `{method: "explicit_schedule", schedule: [{period, ratio}]}`）进入 `credit_pool`；<br>• 不作发生当期所得税费用全额扣除，而是将剔除可抵进项后的净支出 `B` 作为折旧原值，按 `depreciation`（`{method: "straight_line", life_years, residual_ratio, salvage_recovery}`）计提企业所得税税前直线折旧。 |

### 金额来源与折旧期间

- **直线折旧公式**：有效残值 $R = \text{residual\_ratio} \times B$，折旧期内每年折旧额为 $(B - R) / \text{life\_years}$（当 $B = 0$ 时不计提折旧）。
- **起提年度规则**：
  - 新建设备初建投资（`construction`）：自**运营第 1 年**起连续计提 `life_years` 年（超出评价期末的剩余年份不进入期内所得税扣除）；
  - 新建设备资本化周期大修（`maintenance` 中绑定 `kind: capital` 科目的 `annual_series` 条目，发生在运营第 $j$ 年）：自**下一运营年 $j+1$** 起连续计提 `life_years` 年，严禁与当期费用化重复扣除。
- **期末残值回收（`salvage_recovery`）**：`salvage_recovery: true` 时，评价期末（`CF[E]`）自动回收该笔资本化资产在评价期末尚未折旧完毕的剩余账面净值（对已提满折旧年限的初建资产即为残值 $R = \text{residual\_ratio} \times B$）作为税后净现金流入；设为 `false`（如电芯更换无残值）时不产生自动期末回款，无需亦不得再通过 `net_cashflows` 重复手工补记同一残值。

## 通用金额引用目标语义

除设备实例内聚费用外，项目级特殊合同或全局资金项（如按装机功率垫付的流动资金、跨设备母线分流结算等）通过财务三件套内的可选扩展节 `amounts`、`cash_movements`、`assets` 与 `net_cashflows` 表达（字段级定义见[命名金额、支付与资产](finance-relations.md)）：

- **金额、发生与用途分离**：纯数值配方（`amounts`）只定义计算公式，不自动扣减现金或计税；实际收付由 `cash_movements`（绑定 `tax_category` 参与涉税核算）或 `net_cashflows`（不涉税纯税后净现金流）显式触发。
- **显式口径与期间**：严格区分标量（`scalar`）、财务评价年（`financial_year`）与税务结算月（`tax_month`）三类坐标轴。
- **派生附加税与建设激活**：附加税按指定增值税抵扣池当期实缴税额乘已知费率计取；新建设备固定费用随选建开关的触发语义见[费用发生条件](assembly-yaml.md#费用发生条件)。

## `ies.finance-profile@1.0.0`

### 完整示例

```yaml
schema: ies.finance-profile
schema_version: "1.0.0"
profile:
  id: cn-general-industrial
  region: CN-General
  currency: CNY
  base_year: 2026
  price_basis: tax_inclusive
credit_pools:
  main_pool:
    opening_credit: {value: "0", unit: CNY}
    receivable_policy: end_receivable
    refunds: []
tax_categories:
  power_trade:
    kind: operating
    display_name: 电力购售交易
    vat_rate: {value: "0.13", unit: "1"}
    deductible_ratio: {value: "1", unit: "1"}
    credit_pool: main_pool
    cit_included: true
  gas_heat_trade:
    kind: operating
    display_name: 燃气与热力购售
    vat_rate: {value: "0.09", unit: "1"}
    deductible_ratio: {value: "1", unit: "1"}
    credit_pool: main_pool
    cit_included: true
  om_service:
    kind: operating
    display_name: 日常运维服务
    vat_rate: {value: "0.06", unit: "1"}
    deductible_ratio: {value: "1", unit: "1"}
    credit_pool: main_pool
    cit_included: true
  equip_10y:
    kind: capital
    display_name: 机电与储能设备（10年折旧）
    vat_rate: {value: "0.13", unit: "1"}
    deductible_ratio: {value: "1", unit: "1"}
    credit_pool: main_pool
    vat_confirmation: {method: payment_period}
    depreciation:
      method: straight_line
      life_years: 10
      residual_ratio: {value: "0.05", unit: "1"}
      salvage_recovery: true
  civil_20y:
    kind: capital
    display_name: 建安工程（20年折旧）
    vat_rate: {value: "0.09", unit: "1"}
    deductible_ratio: {value: "1", unit: "1"}
    credit_pool: main_pool
    vat_confirmation: {method: payment_period}
    depreciation:
      method: straight_line
      life_years: 20
      residual_ratio: {value: "0.05", unit: "1"}
      salvage_recovery: true
  overhaul_10y:
    kind: capital
    display_name: 资本化大修换件（10年折旧无残值）
    vat_rate: {value: "0.09", unit: "1"}
    deductible_ratio: {value: "1", unit: "1"}
    credit_pool: main_pool
    vat_confirmation: {method: payment_period}
    depreciation:
      method: straight_line
      life_years: 10
      residual_ratio: {value: "0", unit: "1"}
      salvage_recovery: false
surtaxes:
  urban_tax:
    display_name: 城市维护建设税
    axis: tax_month
    base_pool: main_pool
    rate: {value: "0.07", unit: "1"}
    payment_lag: 0
    cit_deductible: true
  edu_surcharge:
    display_name: 教育费附加与地方教育附加
    axis: tax_month
    base_pool: main_pool
    rate: {value: "0.05", unit: "1"}
    payment_lag: 0
    cit_deductible: true
income_tax:
  enabled: true
  rate: {value: "0.25", unit: "1"}
  loss_carryforward_years: 5
  opening_losses: []
net_cashflows: {}
amounts: {}
cash_movements: {}
assets: {}
```

### 字段表

| 路径 | 必填 | 规则与说明 |
|---|---|---|
| `schema` / `schema_version` | 是 | 固定 `ies.finance-profile` / `"1.0.0"` |
| `profile.id` | 是 | 稳定小写标识符（如 `cn-general-industrial`），供 Overrides 与 Effective 引用 |
| `profile.region` | 是 | 地区显示标签，不参与数值计算 |
| `profile.currency` | 是 | 项目结算币种（如 `CNY` / `USD`） |
| `profile.base_year` | 是 | 整数财务基准年（`1900–2999`），与项目运行 `start_year` 独立 |
| `profile.price_basis` | 是 | `tax_inclusive`（含税价口径）或 `tax_exclusive`（不含税价口径）；约束装配 `economics` 全部设备价格与本财务配置的默认含税口径一致 |
| `credit_pools` | 是 | 增值税共享留抵池映射（无 VAT 时显式写 `{}`）：`{opening_credit: Money, receivable_policy: "end_receivable", refunds: [{period, amount, arrival_period}]}`；`period` 与 `arrival_period` 为 `1..12E` 正整数税务月，`end_receivable` 表示期末未退完的留抵余额不计入期内现金流 |
| `tax_categories` | 是 | 标准财税与折旧科目字典（至少包含项目设备实际引用的科目；纯税前测算可声明零税率科目） |
| `surtaxes` | 是 | 基于实缴增值税派生的附加税映射（无附加税写 `{}`）：`{display_name, axis: "tax_month"\|"financial_year", base_pool, rate, payment_lag, cit_deductible}`；更通用的跨规则派生税见[派生税费](finance-relations.md#派生税费) |
| `income_tax` | 是 | 企业所得税全局规则：`{enabled: bool, rate, loss_carryforward_years, opening_losses: [{amount, last_usable_year}]}`；`enabled: false` 时跳过所得税与折旧抵税计算 |
| `net_cashflows` | 是 | 项目级额外税后净现金项（无则写 `{}`）：`{at, direction: "inflow"\|"outflow", amount}`，其中 `at` 为 `{kind: "evaluation_end"}` 或 `{kind: "financial_year", year}`，`amount` 为 `{kind: "fixed", value}` 或 `{kind: "amount_ref", id}` |
| `amounts` / `cash_movements` / `assets` | 否 | 可选项目级全局金额公式、具名收付与自定义组合资产（省略规范化为 `{}`），字段见[命名金额、支付与资产](finance-relations.md) |

### 月份日价格

分月日内电价曲线（`kind: monthly_daily`）与全期/循环价格序列（`kind: time_series`）、按月梯度计价（`kind: monthly_tiered`）均已在 `1.8.0` 迁入装配设备实例端口 `devices.<id>.economics.energy_tariffs.<port>.pricing`，不再存放在地区财务画像中；完整写法见[四类能源定价方式](assembly-yaml.md#四类能源定价方式-pricing)。

### 时间口径与分量

- **三轴严格区分**：仿真运行步 `step`（由项目基线分辨率与运营年 $N$ 推导）、税务结算月 `tax_month`（`1..12E`，建设付款时点 `t` 对应月 `12t+1`，评价年 `y` 对应年尾月 `12y`）与财务评价年 `financial_year`（`0..E`，其中 `0..K` 为建设付款期，`K+1..K+N` 为运营第 `1..N` 年）。
- **年度与逐月分量向税务月的固定映射**：
  - 端口 `energy_tariffs`、`max_capacity_charge` 与 `interface_flow` 变动维护项天然按每个公历运营自然月归集并在当月确认增值税进/销项；
  - 新建设备 `construction`：当绑定 `capital` 科目的 `vat_confirmation` 为 `{method: "payment_period"}` 时，按建设付款时点 `t` 在税务月 `12t + 1` 确认进项增值税；为 `explicit_schedule` 时按显式声明的税务月与比例确认；
  - 新建设备按年声明的维护项（`annual_constant` 与 `annual_series`，发生在运营第 $j$ 年，即评价年 $y = K + j$）：统一固定在该评价年的**年尾税务月 `12 * (K + j)`** 确认增值税进项（若 `annual_series` 绑定的 `capital` 科目显式配置了 `vat_confirmation: {method: "explicit_schedule", schedule}`，则以 `explicit_schedule` 指定的税务月为准，无需在设备上另配月份字段）。

## `ies.finance-overrides@1.0.0`

常规项目直接引用地区 `FinanceProfile` 即可零覆盖运行（仅提交含 `schema`、`schema_version`、`profile_ref` 三字段的空覆盖文档）。当项目有特定城建税档位（如市区 7% 改为县镇 5%）、期初留抵税额、期初未弥补亏损、项目流动资金或特殊合同公式时，通过 `FinanceOverrides` 做稀疏覆盖：

```yaml
schema: ies.finance-overrides
schema_version: "1.0.0"
profile_ref:
  id: cn-general-industrial
surtaxes:
  urban_tax:
    rate: {value: "0.05", unit: "1"}
credit_pools:
  main_pool:
    opening_credit: {value: "50000", unit: CNY}
tax_categories:
  custom_overhaul_8y:
    kind: capital
    display_name: 项目定制8年折旧大修科目
    vat_rate: {value: "0.09", unit: "1"}
    deductible_ratio: {value: "1", unit: "1"}
    credit_pool: main_pool
    vat_confirmation: {method: payment_period}
    depreciation:
      method: straight_line
      life_years: 8
      residual_ratio: {value: "0", unit: "1"}
      salvage_recovery: false
amounts:
  working_capital_amt:
    unit: CNY
    axis: scalar
    constant: {value: "0", unit: CNY}
    terms:
      wc_per_kw:
        coefficient: {value: "30", unit: CNY/kW}
        source:
          kind: device_property
          instance: battery_1
          property: rated_power_kw
net_cashflows:
  working_capital_out:
    at: {kind: financial_year, year: 2}
    direction: outflow
    amount: {kind: amount_ref, id: working_capital_amt}
  working_capital_in:
    at: {kind: evaluation_end}
    direction: inflow
    amount: {kind: amount_ref, id: working_capital_amt}
```

### 字段表与覆盖纪律

| 位置 | 允许覆盖范围与限制 |
|---|---|
| `schema` / `schema_version` / `profile_ref` | 固定字头与 `{id}`；无覆盖时只写这三个字段 |
| `tax_categories.*` | 允许修改已有科目的税率/可抵比例/折旧年限/残值率与 `salvage_recovery`，并允许**新增**项目专属财税科目（禁止改变已有科目的 `kind` 或删除 Profile 已有科目） |
| `credit_pools.*` | 允许覆盖已有池的 `opening_credit` 与 `refunds`（不可改变 `receivable_policy`） |
| `surtaxes.*` / `income_tax` | 允许覆盖已有附加税的 `rate`/`payment_lag` 及所得税的 `enabled`/`rate`/`loss_carryforward_years`/`opening_losses` |
| `net_cashflows` / `amounts` / `cash_movements` / `assets` | 允许覆盖已有条目参数或新增项目级全局收付、公式与资产条目 |
| 禁改顶层属性 | `currency`、`base_year`、`price_basis`（须在地区 Profile 层确定） |

## `ies.effective-finance-config@1.0.0`

由确定性合并器 `merge(FinanceProfile, FinanceOverrides | None)` 生成（顶层将 `profile` 展开为 `profile_id`、`currency`、`base_year`、`price_basis`，其余节保存合并后的完整规范字典），作为装配校验、计算构模与后置财务评价唯一消费的不可变通用财税快照。
