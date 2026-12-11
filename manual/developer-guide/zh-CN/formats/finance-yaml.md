# 财务 YAML 契约

> 契约标识：`ies.finance-profile`、`ies.finance-overrides`、`ies.effective-finance-config`；目标 `schema_version`：`"1.0.0"`（`1.8.0` 生效目标契约）；项目包推荐文件名：`finance_profile.yaml`、`finance_overrides.yaml`、`effective_finance.yaml`

本页是财务三件套（地区通用财税预设 `FinanceProfile`、项目稀疏覆盖 `FinanceOverrides` 与确定性合并快照 `EffectiveFinanceConfig`）的唯一字段级正文。整体财务边界与规划/评价规则见[财务计算](../modules/finance.md)，配套版本规则见[单一当前契约](../file-formats.md#单一当前契约与项目包依赖)。

```text
FinanceProfile（地区通用财税预设，禁止引用具体项目设备 ID，人工以 YAML 编写）
FinanceOverrides（项目级稀疏覆盖与项目全局公式，人工以 YAML 编写，无覆盖时为空覆盖）
        │
        ▼ 确定性合并 + 领域引用与无环校验
EffectiveFinanceConfig（不可变地区财税快照，禁止人工编写）
        │
        ▼ 精确引用（设备具体造价、维护费与端口能源价格均在装配设备实例 economics 内声明）
assembly / computation / 项目包
```

- **职责边界（`1.8.0`）**：财务三件套**仅承载地区通用的财税会计处理规则与可选项目级全局收付扩展**，不再包含具体设备的建设/运维单价目录（原 `finance_types`）、能源价格目录（原 `energy_prices`）或需量费率目录（原 `demand_charges`）。地区 `FinanceProfile` 保持纯跨项目通用，**禁止在 `FinanceProfile` 内引用任何具体项目设备实例、系统方程块或建设单元 ID**（项目实例级全局公式仅允许写在 `FinanceOverrides` 中）。Web 前端财务配置页统一采用 **YAML 文本编辑与只读展示**（解析器兼容直接粘贴 JSON）。
- **独立溯源与升级清理原则**：财务配置随项目包迁移时，导入阶段须根据包内原始 `FinanceProfile` 与 `FinanceOverrides` 重新合并校验财务快照。`2.0` 正式发布前遵循单一当前契约规则，升级 `1.8.0` 时直接清理未迁移的 `1.7` 旧项目草稿数据，已封存的历史结果证据（`Evidence`）保持只读原貌、绝不重写。

### 金额与比例原子取值边界总表

所有带单位数值原子均写作 `{value, unit}`，其中 `value` 为有限十进制定点字符串（禁止 `float`、`NaN`/`Infinity`、`null` 与前后空白），各字段取值范围严格固定如下：

| 原子类别 | 适用字段位置 | `unit` 与数值范围约束 |
|---|---|---|
| 无量纲比例原子 | `vat_rate`、`deductible_ratio`、`residual_ratio`、`surtaxes.*.rate`、`income_tax.rate` | `unit` 固定为 `"1"`，满足 `0 <= value <= 1` |
| 非负金额/单价原子 | `construction[]`（`fixed`、`linear[].unit_cost`）、`maintenance[]`（`unit_cost`、`schedule.*`）、`max_capacity_charge.rate`、`opening_credit`、`refunds[].amount`、`opening_losses[].amount`、`net_cashflows.*.amount.value` | 匹配对应货币或复合业务单位，满足 `value >= 0` |
| 严格正数阈值原子 | `monthly_tiered.tiers[]` 前序档位 `up_to` | 匹配端口聚合能量单位，满足 `value > 0` 且按档严格递增（末档 `up_to` 为 `null`） |
| 允许负值的有符号原子 | 端口能源单价（`constant.value`、`time_series`、`monthly_daily`、`monthly_tiered.tiers[].price`）、`amounts`（`constant`、`terms.*.coefficient`） | 匹配对应单价或金额单位，允许正、零、负有限十进制数 |

## 标准财税与折旧科目字典 `tax_categories`

`tax_categories` 是连接**装配设备实例上的具体费用**与**地区通用税制/折旧政策**的唯一桥梁。设备上的每笔建设费、维护费、能源购售费、最大容量费（以及可选具名收付 `cash_movements` 与组合资产 `assets`）均通过 `tax_category` 引用此处声明的科目 ID（`lower_snake_case`），按 `kind` 分为两类判别联合：

| `kind` | 适用费用项 | 必填字段与核算语义 |
|---|---|---|
| `operating` | 已建设备端口 `energy_tariffs` / `max_capacity_charge`、新建设备费用化 `maintenance`、具名收付 `cash_movements` | `{kind: "operating", display_name, vat_rate, deductible_ratio, credit_pool, cit_included}`（6 项全部必填）：<br>• **按 `price_basis` 统一折算 `gross` 与全额增值税 $\text{VAT}_{\text{full}}$**：记月度/当期带符号原始结算额为 $M$（`raw`）、税率为 $v = \text{vat\_rate}$；当 `price_basis: tax_inclusive` 时 $\text{gross} = M,\ \text{VAT}_{\text{full}} = M \cdot \frac{v}{1 + v}$；当 `price_basis: tax_exclusive` 时 $\text{gross} = M \cdot (1 + v),\ \text{VAT}_{\text{full}} = M \cdot v$（负电价时段沿同一合同方向在当月内做带符号线性冲减）；<br>• **购入/支出侧**（`direction: purchase`、最大容量费、维护费、流出收付）：可抵进项增值税 $\text{deductible\_input} = \text{VAT}_{\text{full}} \cdot \text{deductible\_ratio}$ 送入 `credit_pool`（无专票不可抵扣填 `deductible_ratio: "0"`，纯收入科目固定填 `"1"`），净支出 $\text{net\_basis} = \text{gross} - \text{deductible\_input}$ 在 `cit_included: true` 时计入当年企业所得税税前可扣成本；<br>• **外售/收入侧**（`direction: sale`、流入收付）：销项增值税 $\text{output\_tax} = \text{VAT}_{\text{full}}$ 送入 `credit_pool`，净收入 $\text{net\_revenue} = \text{gross} - \text{output\_tax}$ 在 `cit_included: true` 时计入当年企业所得税应税收入。 |
| `capital` | 新建设备 `construction[]`、新建设备资本化大修 `maintenance[]`（限 `kind: annual_series`）、全局组合 `assets` | `{kind: "capital", display_name, vat_rate, deductible_ratio, credit_pool, depreciation}`（6 项全部必填，不设绝对月份 `vat_confirmation`）：<br>• 对新建设备 `construction[]` 与资本化 `annual_series` 维护项，按与上行完全一致的 `price_basis` 公式由原始金额 $M$ 折算含税支出 `gross` 与可抵进项 $\text{deductible\_input} = \text{VAT}_{\text{full}} \cdot \text{deductible\_ratio}$，并在固定发生当期（见下方「时间口径与分量」）送入 `credit_pool`；对全局组合 `assets`，进项 VAT 已由原 `cash_movements` 确认，此处不二次拆算进项税；<br>• 净支出 $B = \text{net\_basis} = \text{gross} - \text{deductible\_input}$ 不作发生当年所得税费用全额扣除，而是形成独立资本化资产并按 `depreciation`（`{method: "straight_line", life_years, residual_ratio, salvage_recovery}`）计提直线折旧与期末残值。 |

- **`price_basis` 两种口径简短对照示例**（以原始售电结算额 $M = 100\text{ CNY}$、$v = 0.13$ 为例）：`tax_inclusive` 下 $\text{gross} = 100$、$\text{output\_tax} = 100 \times 0.13 / 1.13 \approx 11.5044$、$\text{net\_revenue} \approx 88.4956$；`tax_exclusive` 下 $\text{gross} = 113$、$\text{output\_tax} = 13$、$\text{net\_revenue} = 113 - 13 = 100$（购入侧若 $d = 0$ 不可抵扣，则 `tax_exclusive` 下 $\text{gross} = 113$、$\text{deductible\_input} = 0$、$\text{net\_basis} = 113$）。
- **`credit_pool: null` 的唯一双向等价规则**：**当且仅当 `vat_rate` 精确为 `"0"`**（免税、无增值税或纯税前测算科目）时，`credit_pool` **必须**为 `null`（禁止零税率科目绑定非空抵扣池）；凡 `vat_rate > 0` 的科目，`credit_pool` **必须**指向 `credit_pools` 中已声明的抵扣池 ID（有增值税但不可抵扣的普通发票支出须填有效 `credit_pool` 并设 `deductible_ratio: {value: "0", unit: "1"}`）。

### 金额来源与折旧期间

- **直线折旧公式与账面/税盾解耦**：有效残值 $R = \text{residual\_ratio} \times B$，折旧期内每年折旧额为 $(B - R) / \text{life\_years}$（当 $B = 0$ 时不计提折旧）。**资产账面直线折旧与企业所得税税额计算严格解耦**：无论 `income_tax.enabled` 为 `true` 或 `false`，所有资本化资产均始终按上述规则计算逐年账面折旧与评价期末剩余账面净值；`income_tax.enabled: false` 仅跳过将折旧额抵减企业所得税应税所得的步骤，绝不改变资产剩余账面净值。
- **稳定资产身份与起提年度**：
  - 新建设备建设项（`construction[]` 中条目 `item_id`）：形成稳定资产 `construction:<instance_id>:<item_id>`，自**运营第 1 年**起连续计提 `life_years` 年；
  - 新建设备资本化周期大修（`maintenance[]` 中绑定 `kind: capital` 科目的 `annual_series` 条目，发生在运营第 $j$ 年）：每次发生形成独立稳定资产 `maintenance:<instance_id>:<item_id>:op_year_<j>`，自**下一运营年 $j+1$** 起连续计提 `life_years` 年（超出评价期末的剩余年份不进入期内所得税扣除），严禁与当期费用化重复扣除。
- **期末残值回收（`salvage_recovery`）**：`salvage_recovery: true` 时，评价期末（`CF[E]`）自动将该笔资产在评价期末尚未折旧完毕的剩余账面净值（已提满折旧年限时即为残值 $R = \text{residual\_ratio} \times B$）作为税后净现金流入记入 `salvage_recoveries` 并汇入 `annual_net_flows[E]`；设为 `false`（如电芯更换无残值）时不产生自动期末回款，不得再通过 `net_cashflows` 重复手工补记同一残值。

## 通用金额引用目标语义

除设备实例内聚费用外，项目级特殊合同或全局资金项（如按装机功率垫付的流动资金、存量设备增量运行维护费、跨设备母线分流结算等）通过财务配置内的可选扩展节 `amounts`、`cash_movements`、`assets` 与 `net_cashflows` 表达（字段级定义见[命名金额、支付与资产](finance-relations.md)）：

- **金额、发生与用途分离**：纯数值配方（`amounts`）只定义计算公式，不自动扣减现金或计税；实际收付由 `cash_movements`（绑定 `operating` 科目参与同次优化与涉税核算）或 `net_cashflows`（不涉税纯税后净现金流）显式触发。
- **显式口径与期间**：严格区分标量（`scalar`）、财务评价年（`financial_year`）与税务结算月（`tax_month`）三类坐标轴。
- **派生附加税与选建门控**：附加税按指定增值税抵扣池当期实缴税额（或无环跨税源引用）乘已知费率计取；新建可选建设备的费用自动门控规则见[费用发生条件](assembly-yaml.md#费用发生条件)。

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
| `credit_pools` | 是 | 增值税共享留抵池映射（无 VAT 时显式写 `{}`）：`{opening_credit: Money, receivable_policy: "end_receivable", refunds: [{period, amount, arrival_period}]}`；`period` 与 `arrival_period` 为 `1..12E` 正整数税务月（`arrival_period >= period`），`end_receivable` 表示期末未退完的留抵余额不计入期内现金流 |
| `tax_categories` | 是 | 标准财税与折旧科目字典（至少包含项目设备实际引用的科目；纯税前测算可声明 `vat_rate: "0"` 且 `credit_pool: null` 的科目） |
| `surtaxes` | 是 | 附加税与派生税映射（无附加税写 `{}`）：每项必填 `display_name`、`axis`（`"tax_month"\|"financial_year"`）、`rate`、`payment_lag`、`cit_deductible`，并在 **`base_pool` 与 `base_from` 之间严格二选一互斥**（不可同填或全缺），须与完整同期间财务金额/收付/资产/税务依赖图共同构成有向无环图（DAG，详见[派生税费](finance-relations.md#派生税费)） |
| `income_tax` | 是 | 企业所得税全局规则：`{enabled: bool, rate, loss_carryforward_years, opening_losses: [{amount, last_usable_year}]}`；`enabled: false` 仅跳过所得税税基与税额计算，不改变资本化资产的账面折旧与期末残值回收 |
| `net_cashflows` | 是 | 项目级额外税后净现金项（无则写 `{}`）：`{at, direction: "inflow"\|"outflow", amount}`，其中 `at` 为 `{kind: "evaluation_end"}` 或 `{kind: "financial_year", year}`，`amount` 为 `{kind: "fixed", value}` 或 `{kind: "amount_ref", id}` |
| `amounts` / `cash_movements` / `assets` | 否 | 可选全局金额公式、具名收付与自定义组合资产（省略规范化为 `{}`；地区 `FinanceProfile` 内禁止引用项目具体设备实例/系统块/建设单元 ID），字段见[命名金额、支付与资产](finance-relations.md) |

### 月份日价格

分月日内电价曲线（`kind: monthly_daily`）与全期/循环价格序列（`kind: time_series`）、按月梯度计价（`kind: monthly_tiered`）均已在 `1.8.0` 迁入装配设备实例端口 `devices.<id>.economics.energy_tariffs.<port>.pricing`，不再存放在地区财税预设中；完整写法见[四类能源定价方式](assembly-yaml.md#四类能源定价方式-pricing)。

### 时间口径与分量

- **三轴严格区分**：仿真运行步 `step`（由项目基线分辨率与运营年 $N$ 推导）、税务结算月 `tax_month`（`1..12E`，建设付款时点 `t` 对应月 `12t+1`，评价年 `y` 对应年尾月 `12y`）与财务评价年 `financial_year`（`0..E`，其中 `0..K` 为建设付款期，`K+1..K+N` 为运营第 `1..N` 年）。
- **年度与逐月分量向税务月的唯一固定映射**：
  - 端口 `energy_tariffs`、`max_capacity_charge` 与 `interface_flow` 变动维护项天然按每个公历运营自然月归集并在当月确认增值税进/销项；
  - 新建设备 `construction[]` 各条目：统一跟随任务提交确认的建设付款计划 `construction_payments`，对每笔付款 `{t, ratio}` 在税务月 `12t + 1` 按该比例确认进项增值税；
  - 新建设备按年声明的维护项（`annual_constant` 与 `annual_series`，发生在运营第 $j$ 年，即评价年 $y = K + j$）：统一固定在该评价年的**年尾税务月 `12 * (K + j)`** 确认增值税进项，无需亦不允许在地区科目中配置绝对税务月份。

## `ies.finance-overrides@1.0.0`

常规项目直接引用地区 `FinanceProfile` 即可零覆盖运行（仅提交含 `schema`、`schema_version`、`profile_ref` 三字段的空覆盖文档）。当项目有特定城建税档位（如市区 7% 改为县镇 5%）、期初留抵税额、定制折旧年限科目、项目流动资金或存量/跨设备特殊合同公式时，通过 `FinanceOverrides` 做稀疏覆盖：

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
| `surtaxes.*` / `income_tax` | 允许覆盖已有附加税的 `rate`/`payment_lag`（或新增无环附加税）及所得税的 `enabled`/`rate`/`loss_carryforward_years`/`opening_losses` |
| `net_cashflows` / `amounts` / `cash_movements` / `assets` | 允许覆盖已有条目参数或新增项目级全局收付、引用具体实例的 `amounts` 公式与组合资产条目 |
| 禁改顶层属性 | `currency`、`base_year`、`price_basis`（须在地区 Profile 层确定） |

## `ies.effective-finance-config@1.0.0`

由确定性合并器 `merge(FinanceProfile, FinanceOverrides | None)` 生成（顶层将 `profile` 展开为 `profile_id`、`currency`、`base_year`、`price_basis`，其余节保存合并后的完整规范字典），作为装配校验、计算构模与后置财务评价唯一消费的不可变通用财税快照。
