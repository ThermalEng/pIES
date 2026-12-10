# 命名金额、支付与资产关系

> 所有者：`finance`；状态：`1.8.0` 生效目标契约；上位规范：[架构宪法](../ARCHITECTURE_CONSTITUTION.md)

本页定义财务三件套 `1.0.0` 中面向项目级全局与特殊跨设备结算的可选扩展节：`amounts`、`cash_movements`、`assets` 与**派生税费**。常规单设备的建设费列表、混合维护费列表、端口能源价格与最大使用容量费均直接在[装配 YAML](assembly-yaml.md#设备实例内聚经济配置-economics) 的设备实例上声明，无需编写本页扩展节；地区通用财税科目见[财务 YAML 契约](finance-yaml.md)，评价基准比较见[公共契约](../contracts.md#评价范围与冻结基准)。

## 金额、发生与用途三层分离

1. **金额定义（`amounts`）**：声明纯数值线性公式关系，不自动产生现金流、资产或税前扣除。地区 `FinanceProfile` 内的 `amounts` 严禁引用项目具体设备实例、系统方程块或建设单元（此类项目专属引用仅允许写在项目 `FinanceOverrides` 中）。
2. **经济发生项（`cash_movements` 与 `net_cashflows`）**：拥有独立发生身份，即使复用同一数值配方（如流动资金垫付与期末收回）也是各自独立的收付事件，并完整参与同一次全周期规划求解。
3. **财税用途关联与防重**：涉税经营发生项通过引用 `tax_categories` 中的 `operating` 科目接入增值税与所得税链；组合资本化资产通过 `assets` 归集已发生 `cash_movements` 的净支出并仅取 `capital` 科目的折旧与残值规则，平台按发生身份硬性拦截重复抵扣进项税或同时全额费用化与资本化折旧。

## 通用金额定义 `amounts`

Profile（限不依赖项目实例的通用标量/税源公式）、Overrides 与 Effective 支持可选 `amounts` 映射（省略规范化为 `{}`），按 `constant + sum(coefficient * source)` 声明标量或逐期金额关系：

| 字段 | 规则 |
|---|---|
| `unit` | 必填输出单位（本币金额或本币费率单位，如 `CNY`、`CNY/a`） |
| `axis` | 必填：`scalar`、`financial_year` 或 `tax_month` |
| `constant` | 必填 `Money`，单位须与 `unit` 一致，允许正、零、负有限十进制数（无常数项写 `"0"`） |
| `terms` | 必填映射 `term_id -> {coefficient: Money, source: Reference}`（无项写 `{}`）；`coefficient` 为已知有限十进制数（允许正、零、负），不得为决策量 |

`source` 支持以下显式引用判别联合（禁止直接或间接同期间自引用；前 7 类涉及项目装配实体的引用仅允许在 `FinanceOverrides` / `EffectiveFinanceConfig` 中使用）：

| `kind` | 必填字段与语义 |
|---|---|
| `device_property` | `instance, property`（`period` 省略或 `{kind: "scalar"}`）；直接读取装配中某设备实例的标量技术属性（被规划变量接管时绑定同一决策变量） |
| `device_flow` | `instance, interface, aggregation, period`；读取某设备单向非负端口在指定期间的累计能量/流量（`integrate_positive` 或 `sum_positive`） |
| `system_quantity` | `block, variable, aggregation, period`；引用 `system_equations` 辅助变量（`integrate_positive` 或 `sum_positive`，用于跨设备母线分流计价） |
| `construction_unit` | `unit_ref, period: {kind: "scalar"}`；引用装配建设单元同次 `0/1` 激活状态（单位 `"1"`） |
| `device_cost` | `instance, target, basis, period`；引用新建设备 `construction`（整表或 `construction.<item_id>`）或 `maintenance`（整表或 `maintenance.<item_id>`）金额 |
| `device_tariff` | `instance, interface, basis, period`；引用已建设备端口能源费（`basis: "raw"` 取**带符号原始合同结算额** $\sum p[t]\,e[t]$，保留负电价冲减符号） |
| `device_max_capacity` | `instance, interface, basis, period`；引用已建设备端口按月最大使用容量费（非负） |
| `amount` | `id, period`；引用本映射其他已声明金额 |
| `movement` | `id, basis, period`；按发生期引用独立收付发生项 |
| `asset` | `id, measure, period`；`measure` 为 `basis`（`scalar`）/ `depreciation` / `book_value`（`financial_year`） |
| `tax` | `source, measure, period`；见下表「税额输出引用」 |
| `baseline` | `id, period`；引用本次冻结的 `evaluation.comparison.facts` 别名 |

- **`basis`**：`raw`（来源原口径）、`gross`（含税实际收付款）、`deductible_input`（可抵进项）、`net_basis`（支出 `gross - deductible_input`）或 `net_revenue`（收入 `gross - output_tax`）。
- **`period`**：判别联合支持 `{kind: "scalar"}`、`{kind: "current"}`（同轴当前期间）、`{kind: "financial_year", year}`、`{kind: "tax_month", month}`、`{kind: "year_months", year}`（汇总当年 12 个税务月）与 `{kind: "range", axis, first, last}`（闭区间汇总）。

### 税额输出引用

| `source` | `measure` | 单位与语义 |
|---|---|---|
| `{kind: "pool", id}` | `output_tax` / `deductible_input` / `paid` / `refund_confirmed` / `refund_received` / `credit_balance` / `receivable` | 共享增值税池当月销项合计、可抵进项合计、实缴、确认退税、到账退税、期末留抵或期末应收 |
| `{kind: "income_tax"}` | `taxable_base` / `loss_used` / `assessed` / `paid` | 当年亏损前应税基础、亏损抵扣、应计与实缴企业所得税 |
| `{kind: "surtax", id}` | `assessed` / `paid` | 指定附加税/派生税当期应计或实际支付期金额（`paid` 按 `payment_lag` 滞后后的实际期取值） |

每个 `source`/`measure` 对应的封存输出字段见[税额引用与封存字段](solver-bundle.md#税额引用与封存字段)；进入规划约束的最小入口见[金额引用约束](assembly-yaml.md#金额引用约束)。

## 具名收付 `cash_movements`

`cash_movements.<movement_id>` 定义项目级跨设备、存量设备增量运行维护或含账期偏移的独立涉税经济发生项，完整参与同次优化求解：

| 字段 | 规则 |
|---|---|
| `amount` | 必填 `{kind: "amount", id, period}`，引用输出单位为本币金额的标量或同轴逐期 `amount` |
| `direction` | `inflow`（流入）或 `outflow`（流出） |
| `tax_category` | 可选引用 `tax_categories` 中的 `operating` 科目 ID（`null` 表示不涉税） |
| `recognition` | `{kind: "at", at: TimePoint}` 或 `{kind: "each", axis: "financial_year"\|"tax_month", first, last}`（其中 `TimePoint` 为判别联合 `{kind: "financial_year", year}`［`at` 下允许 `0..E`］或 `{kind: "tax_month", month}`［`1..12E`］） |
| `payments` | 必填有序列表 `[{offset, ratio}]`；`offset` 为从发生期起算的整数偏移（负值表示预付），`ratio` 为非负十进制字符串且精确合计 `"1"` |

- 确认发生期必须在评价期内，超出评价期末的约定付款封存为 `end_unpaid`，不计入期内现金流。
- 不涉税的垫资与期末回收（如流动资金）直接使用 `net_cashflows.<id>` 并设 `amount: {kind: "amount_ref", id}`。

### 存量设备增量运行维护费标准示例（`FinanceOverrides`）

在坚持画布设备 `existing / new` 严格二分的前提下，若某台存量设备（如 `old_boiler`）在技改保留运行时存在影响调度决策的耗材/水处理变动运维费（如 `0.015 CNY/kWh`），直接在项目 `FinanceOverrides` 中通过 `amounts` + `cash_movements` 纳入同次优化与税链（假设建设期 $K=1$、运营期 25 年对应税务月 `13..312`）：

```yaml
amounts:
  old_boiler_var_om_monthly:
    unit: CNY
    axis: tax_month
    constant: {value: "0", unit: CNY}
    terms:
      heat_wear:
        coefficient: {value: "0.015", unit: CNY/kWh}
        source:
          kind: device_flow
          instance: old_boiler
          interface: heat_out
          aggregation: integrate_positive
          period: {kind: current}
cash_movements:
  old_boiler_var_om:
    amount: {kind: amount, id: old_boiler_var_om_monthly, period: {kind: current}}
    direction: outflow
    tax_category: om_service
    recognition: {kind: each, axis: tax_month, first: 13, last: 312}
    payments:
      - {offset: 0, ratio: "1"}
```

## 资本化与计提 `assets`

常规新建设备的建设费与周期大修直接通过各自绑定的 `kind: capital` 财税科目自动完成资本化与直线折旧，无需声明 `assets`。仅当需要将自定义 `cash_movements`（如分期支付的专项许可/场地准备合同）组合为折旧资产时，才在 `assets.<asset_id>` 中声明：

| 字段 | 规则 |
|---|---|
| `basis_from` | 引用 `movement` 的 `net_basis`（`{kind: "movement", id, basis: "net_basis", period}`），或引用仅由 `movement` `net_basis` 项组成的纯线性加权组合 `amount`（`{kind: "amount", id, period: {kind: "scalar"}}`，其 `constant` 必须为 `"0"` 且各项系数非负） |
| `tax_category` | 必填，引用 `EffectiveFinanceConfig.tax_categories` 中 `kind: capital` 的折旧科目 ID——**此处仅消费该科目的 `depreciation`（直线折旧年限、残值率与 `salvage_recovery`），绝不二次拆算进项 VAT** |
| `capitalized_at` | 必填 `TimePoint`（资本化时点：按评价年 `{kind: "financial_year", year}` 时须满足 `year < K + available_from`；按税务月 `{kind: "tax_month", month}` 时须满足 `month <= 12 * (K + available_from - 1)`） |
| `available_from` | 必填正整数运营年（`1..N`，最早开始计提直线折旧的运营年度） |

- **进项 VAT 与所得税扣除唯一职责防重**：被 `assets` 引用的底层 `cash_movements` 负责且仅负责确认一次进项 VAT（无增值税填 `tax_category: null`；含可抵进项增值税时绑定 `cit_included: false` 的 `operating` 科目按发生期进抵扣池），`assets` 只对其剔除进项后的 `net_basis` 计提折旧，严禁绑定 `cit_included: true` 导致当期费用化与资本化折旧双重扣除；同一 `cash_movements` 发生项被各 `assets` 分配的总份额不得超过 `1`。示例（`CNY`、`K=1`、`E>=2`）：

```yaml
amounts:
  license_quote:
    unit: CNY
    axis: scalar
    constant: {value: "100000", unit: CNY}
    terms: {}
cash_movements:
  license_invoice:
    amount: {kind: amount, id: license_quote, period: {kind: scalar}}
    direction: outflow
    tax_category: null
    recognition: {kind: at, at: {kind: financial_year, year: 0}}
    payments:
      - {offset: 0, ratio: "0.4"}
      - {offset: 1, ratio: "0.6"}
assets:
  license_asset:
    basis_from:
      kind: movement
      id: license_invoice
      basis: net_basis
      period: {kind: financial_year, year: 0}
    tax_category: equip_10y
    capitalized_at: {kind: financial_year, year: 1}
    available_from: 1
```

## 派生税费

- **互斥税源与完整同期间财税无环（DAG）约束**：`surtaxes.<id>` 每条规则必须在 **`base_pool` 与 `base_from` 之间严格二选一互斥**：
  - 简写池附加税（`base_pool: <pool_id>`）：直接按指定增值税抵扣池当期实缴增值税额 `paid * rate` 计取；
  - 跨税源通用派生税（`base_from: {kind: "tax", source, measure, period}`）：引用「税额输出引用」中的明确税额输出（`period` 为 `current` 或 `year_months`）；
  - **无环范围**：有向无环图（DAG）约束适用于**完整的同期间财务金额、收付、资产与税务依赖图**（覆盖 `amounts`、`cash_movements`、`assets`、`credit_pools`、`surtaxes` 与 `income_tax` 之间的全部同期间引用及 `cit_deductible` / `cit_included` 税前扣除反馈，例如禁止某条 `cit_deductible: true` 的附加税引用同年度 `income_tax` 形成同期间循环），任何直接或间接同期间循环均在财务校验边界拒绝；正常的跨期递推（增值税留抵结转、企业所得税亏损结转及引用历史期间税额）不属于禁止循环。
- 应计额在 `period + payment_lag` 期发生现金支付（超出评价期末不计入期内现金流），并在 `cit_deductible: true` 时按应计期计入企业所得税税前扣除。

## 合并、冻结与能力边界

| 扩展节 | Overrides 覆盖规则 | 所需生成器能力 |
|---|---|---|
| `amounts` | 可新增项目公式（含引用装配实例的公式）或替换已有 `constant`/`coefficient` 及固定期间 | `finance.amount_references` |
| `cash_movements` | 可新增项目收付或整体替换 `recognition`、`payments`、`tax_category` | `finance.cash_movements` |
| `assets` | 可新增组合资产或替换 `capitalized_at`、`available_from`、`tax_category` | `finance.assets` |
| `surtaxes` | 可覆盖 `rate`/`payment_lag` 或新增无环项目附加税 | `finance.derived_tax` |

以上扩展节仅在非空时触发对应生成器能力检查（均依赖 `finance.financial_facts`）；对应同次解输出字段见[关系事实映射](solver-bundle.md#关系事实映射)。
