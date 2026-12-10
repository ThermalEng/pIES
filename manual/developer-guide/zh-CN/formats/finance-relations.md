# 命名金额、支付与资产关系

> 所有者：`finance`；状态：`1.8.0` 生效目标契约；上位规范：[架构宪法](../ARCHITECTURE_CONSTITUTION.md)

本页定义财务三件套 `1.0.0` 中面向项目级全局与特殊跨设备结算的可选扩展节：`amounts`、`cash_movements`、`assets` 与**派生税费**。常规单设备的建设费、混合维护费、端口能源价格与最大使用容量费均直接在[装配 YAML](assembly-yaml.md#设备实例内聚经济配置-economics) 的设备实例上声明，无需编写本页扩展节；地区通用财税科目见[财务 YAML 契约](finance-yaml.md)，评价基准比较见[公共契约](../contracts.md#评价范围与冻结基准)。

## 金额、发生与用途三层分离

1. **金额定义（`amounts`）**：声明纯数值线性公式关系，不自动产生现金流、资产或税前扣除。
2. **经济发生项（`cash_movements` 与 `net_cashflows`）**：拥有独立发生身份，即使复用同一数值配方（如流动资金垫付与期末收回）也是各自独立的收付事件。
3. **财税用途关联**：涉税经营发生项通过引用 `tax_categories` 中的 `operating` 科目（或经 `assets` 组合后引用 `capital` 折旧科目）接入增值税与所得税链；平台按发生身份拦截重复支付或同时全额费用化与资本化折旧。

## 通用金额定义 `amounts`

Profile、Overrides 与 Effective 支持可选 `amounts` 映射（省略规范化为 `{}`），按 `constant + sum(coefficient * source)` 声明标量或逐期金额关系：

| 字段 | 规则 |
|---|---|
| `unit` | 必填输出单位（本币金额或本币费率单位，如 `CNY`、`CNY/a`） |
| `axis` | 必填：`scalar`、`financial_year` 或 `tax_month` |
| `constant` | 必填 `Money`，单位须与 `unit` 一致（无常数项写 `"0"`） |
| `terms` | 必填映射 `term_id -> {coefficient: Money, source: Reference}`（无项写 `{}`）；`coefficient` 为已知有限十进制数，不得为决策量 |

`source` 支持以下显式引用判别联合（禁止直接或间接同期间自引用）：

| `kind` | 必填字段与语义 |
|---|---|
| `device_property` | `instance, property`（`period` 省略或 `{kind: "scalar"}`）；直接读取装配中某设备实例的标量技术属性（被规划变量接管时绑定同一决策变量，无需在设备上伪造零单价费用项） |
| `device_flow` | `instance, interface, aggregation, period`；读取某设备单向非负端口在指定期间的累计能量/流量（`integrate_positive` 或 `sum_positive`） |
| `system_quantity` | `block, variable, aggregation, period`；引用 `system_equations` 辅助变量（`integrate_positive` 或 `sum_positive`，用于跨设备母线分流计价） |
| `construction_unit` | `unit_ref, period: {kind: "scalar"}`；引用装配建设单元同次 `0/1` 激活状态（单位 `"1"`） |
| `device_cost` | `instance, target, basis, period`；引用新建设备 `construction` 或 `maintenance`（整项或 `maintenance.<item_id>`）金额 |
| `device_tariff` / `device_max_capacity` | `instance, interface, basis, period`；引用已建设备端口能源费或最大使用容量费原始正额 |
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

`cash_movements.<movement_id>` 定义项目级跨设备或含账期偏移的独立涉税经济发生项（如按 `system_equations` 母线分流电量逐月向第三方结算的合同购电费）：

| 字段 | 规则 |
|---|---|
| `amount` | 必填 `{kind: "amount", id, period}`，引用输出单位为本币金额的标量或同轴逐期 `amount` |
| `direction` | `inflow`（流入）或 `outflow`（流出） |
| `tax_category` | 可选引用 `tax_categories` 中的 `operating` 科目 ID（`null` 表示不涉税或交由下方 `assets` 单独资本化） |
| `recognition` | `{kind: "at", at: TimePoint}` 或 `{kind: "each", axis: "financial_year"\|"tax_month", first, last}`（其中 `TimePoint` 为判别联合 `{kind: "financial_year", year}`［`at` 下允许 `0..E`］或 `{kind: "tax_month", month}`［`1..12E`］） |
| `payments` | 必填有序列表 `[{offset, ratio}]`；`offset` 为从发生期起算的整数偏移（负值表示预付），`ratio` 为非负十进制字符串且精确合计 `"1"` |

- 确认发生期必须在评价期内，超出评价期末的约定付款封存为 `end_unpaid`，不计入期内现金流。
- 不涉税的垫资与期末回收（如流动资金）直接使用 `net_cashflows.<id>` 并设 `amount: {kind: "amount_ref", id}`。

## 资本化与计提 `assets`

常规新建设备的建设费与周期大修直接通过各自绑定的 `kind: capital` 财税科目自动完成资本化与直线折旧，无需声明 `assets`。仅当需要将自定义 `cash_movements`（如分期支付的专项许可/改造合同）组合为折旧资产时，才在 `assets.<asset_id>` 中声明：

| 字段 | 规则 |
|---|---|
| `basis_from` | 引用 `movement` 的 `net_basis`（`{kind: "movement", id, basis: "net_basis", period}`），或引用仅由 `movement` `net_basis` 项组成的纯线性加权组合 `amount`（`{kind: "amount", id, period: {kind: "scalar"}}`，其 `constant` 必须为 `"0"` 且各项系数非负） |
| `tax_category` | 必填，引用 `EffectiveFinanceConfig.tax_categories` 中 `kind: capital` 的折旧科目 ID（提供直线折旧年限、残值率与 `salvage_recovery` 规则） |
| `capitalized_at` | 必填 `TimePoint`（资本化时点：按评价年 `{kind: "financial_year", year}` 时须满足 `year < K + available_from`；按税务月 `{kind: "tax_month", month}` 时须满足 `month <= 12 * (K + available_from - 1)`） |
| `available_from` | 必填正整数运营年（`1..N`，最早开始计提直线折旧的运营年度） |

同一底层 `cash_movements` 发生项被各 `assets` 分配的总份额不得超过 `1`；已被 `assets` 资本化的 `cash_movements` 其自身 `tax_category` 只能为 `null` 或 `cit_included: false` 的仅进项抵扣科目，严禁同时作为当期费用全额扣除。示例（`CNY`、`K=1`、`E>=2`）：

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

### 派生税费

- **标准池派生附加税（`surtaxes.<id>`）**：直接按指定增值税抵扣池 `base_pool` 的当期实缴增值税额 `paid * rate` 计取，在 `period + payment_lag` 期发生现金支付，并在 `cit_deductible: true` 时按应计期计入企业所得税税前可扣税金及附加。
- **跨税源通用派生税**：若需引用非抵扣池实缴额的其他税额输出（参见上文「税额输出引用」），可在 `surtaxes.<id>` 中以 `base_from: {kind: "tax", source, measure, period}` 替代简写 `base_pool`。

## 合并、冻结与能力边界

| 扩展节 | Overrides 覆盖规则 | 所需生成器能力 |
|---|---|---|
| `amounts` | 可新增项目公式或替换已有 `constant`/`coefficient`、实例范围及固定期间 | `finance.amount_references` |
| `cash_movements` | 可新增项目收付或整体替换 `recognition`、`payments`、`tax_category` | `finance.cash_movements` |
| `assets` | 可新增组合资产或替换 `capitalized_at`、`available_from`、`tax_category` | `finance.assets` |
| `surtaxes` | 可覆盖 `rate`/`payment_lag` 或新增项目附加税 | `finance.derived_tax` |

以上扩展节仅在非空时触发对应生成器能力检查（均依赖 `finance.financial_facts`）；对应同次解输出字段见[关系事实映射](solver-bundle.md#关系事实映射)。
