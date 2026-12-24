# 财务计算

> 代码边界：`backend/iesplan/finance/`；文件格式正文：[财务 YAML 契约](../formats/finance-yaml.md)、[命名金额、支付与资产](../formats/finance-relations.md)

`finance` 管理区域财务基准与项目覆盖三件套的领域校验和合并，定义参与全周期规划优化的成本、收入、资产折旧与税务现金流关系，并基于同次解产出项目投资口径的财务评价结果。

## 职责与边界

- **地区通用财税三件套管理**：拥有地区 `FinanceProfile`、项目 `FinanceOverrides` 与 `EffectiveFinanceConfig` 的领域校验与确定性合并语义，向装配、规划与计算暴露不可变的地区通用财税与 `tax_categories` 科目快照（字段结构以[财务 YAML 契约](../formats/finance-yaml.md)为唯一正文）。
- **设备内聚费用与财税科目衔接**：设备多科目建设费列表（`construction[]`）、混合维护费列表（`maintenance[]`：`annual_constant` + `annual_series` + `interface_flow`）、端口能源购售费（`energy_tariffs`：按合同交易方向 `purchase` / `sale` 在自然月内执行带符号线性结算与同侧红字冲减，不逐时翻转进/销项方向；支持常量、分时序列、分月日曲线与按月梯度计价）及按自然月最大使用容量费直接声明在装配设备实例上，每项通过 `tax_category` 引用地区标准财税科目进入增值税留抵池与企业所得税/折旧核算。
- **财税制度与设备原型默认经济参数解耦**：设备库原型（`ies.device-model`）虽可携带与装配节点同构的默认 `economics`（仅引用标准 `tax_category` 槽位 ID，绝不内嵌增值税率、折旧年限或残值制度），但在拖入项目后即固化为该项目节点自身的 `devices.<id>.economics`；`finance` 在合并、规划与评价阶段只消费项目节点已固化的 `economics` 与 `EffectiveFinanceConfig`，绝不在运行期回查全局设备库，亦严禁按设备名称、载体或分类隐式猜测经济属性或财税科目。

### 评价边界与基准

`finance` 支持绝对评价（`absolute`）、分别计税差额评价（`difference`）与外部常量参考（`reference`）三种评价口径（完整输入格式见[评价范围与冻结基准](../contracts.md#评价范围与冻结基准)）：

1. **独立维度**：清晰区分经济承担范围、纳税范围与冻结基准来源；基准事实只能来自用户确认的 `declared` 数据或已封存的 `task_result` 证据，禁止在求解过程中自动构建“零容量基准”或回读草稿。
2. **分别计税原则**：`difference` 模式在双方按各自冻结税务规则计算税后现金流后作差（`CF_with - CF_without`），不对现金差额重新套税率，避免 `Tax(c) - Tax(b) != Tax(c - b)` 带来的口径失真。
3. **同次寻优一致性**：影响应税所得、抵扣余额或约束的基准常量必须在优化求解阶段即纳入关系，不得按税前求解后再扣减基准或税额。

## 税务参与规划与现金流

影响规划决策的增值税、建设进项抵扣、所得税、计税折旧、亏损结转、具名收付及派生税费均由生成器纳入同一次全周期优化求解，最终评价直接消费同次解结果。

### 规划目标与同源评价

全周期税后规划以最大化项目税后净现值（`system.after_tax_npv`）为目标，现金流采用含税实际收付款口径：

```text
CF[t](x) = R_gross[t](x) - O_gross[t](x) - K_gross[t](x)
           - VAT_paid[t](x) - other_tax[t](x) - income_tax[t](x)
           + tax_refund[t](x) + explicit_net_cash[t](x)

maximize NPV_after_tax(x) = Σ(t=0..H) CF[t](x) / (1 + r)^t
```

其中 `t=0..H` 覆盖建设期与运营期，`R_gross` 为含税经营收入，`O_gross` 为经营运维及指定年度维护支出，`K_gross` 按建设付款计划归期；其余为实缴增值税、派生税费、实缴所得税、实际到账退税与显式净现金项。

### 税务核算核心规则

- **增值税、无池销售税与共享池**：对原始结算额 `M` 与税率 `v`，含税口径（`tax_inclusive`）取 `gross = M`、`VAT_full = M*v/(1+v)`，不含税口径（`tax_exclusive`）取 `gross = M*(1+v)`、`VAT_full = M*v`，进项按 `deductible_input = VAT_full * deductible_ratio`、销项按 `output_tax = VAT_full` 确认，并以 `gross - deductible_input` 或 `gross - output_tax` 作为净成本/净收入基础（负电价时段沿所声明合同 `direction` 在当月内线性冲减同侧税基与进/销项税额；`vat_rate == "0"` 时 `credit_pool` 必须为 `null`，`vat_rate > 0` 且 `deductible_ratio == "0"` 的纯采购/建设销售税科目亦允许 `credit_pool: null` 并直接计入成本/折旧原值）。同一抵扣池在每个结算月 `k` 执行 `net[k] = output_VAT[k] - eligible_input_VAT[k] - credit[k-1]`，正值缴税、负值留抵；确认退税按声明额度扣减可用留抵并在 `arrival_period` 计入现金，评价期末未退留抵与未到账应收作为期末余额封存，不计入期内现金收益。
- **账面折旧（直线与法定比例表加速折旧）与所得税解耦**：资本化资产（`construction[]`、`capital` 大修项及组合 `assets`）只要形成且有效净基础 `B > 0`，即按 `straight_line`（每年 `(B - R_effective)/life_years`）或 `schedule`（第 $k$ 个折旧年 `B * rates[k]`，如美国 MACRS 加速折旧表）计提年度账面折旧并更新年末账面净值（供 `salvage_recovery: true` 期末残值自动回收使用，不受 `income_tax.enabled` 开关影响）。启用 `schedule` 折旧时，统一校验所有消费加速折旧规则的**生成器、一体化算法与主财务评价器**均声明 `finance.schedule_depreciation` 能力（碳排、可靠性等无关评价器无需限制）。启用企业所得税（`income_tax.enabled: true`）时，应税收入与可扣费用按剔除已声明销项税与可抵进项后的净口径归集，账面折旧作为税前扣除（资本化支出不重复当期费用扣除，折旧不产生额外现金流出），期初与新生亏损按先到期先用原则在结转年限内抵扣正应税所得；关闭企业所得税（`income_tax.enabled: false`）仅跳过所得税应税基数与税额计征。
- **单一结算币种、币种无关地区财税模板与无汇率多地区设备预设**：项目采用所在地区与单一结算币种，求解器与财务评价器全程只处理单一币种，**平台不引入汇率换算**；内置地区财税模板保持币种无关（无需按币种重复维护多份模板），选用时按项目结算币种生成具有独立唯一 ID 的正式 `FinanceProfile` 并保留自定义同币种预设兼容性；设备原型按地区声明经济预设，拖入项目时仅在地区、币种与含税口径均匹配时自动带入，未匹配时经济参数留空并只读展示其他地区参考报价。
- **纯计算对照接口**：模块公开无状态纯函数（金额含税拆分、单期抵扣结转、直线折旧与亏损结转），供测试及结果验证对照使用。

### 求解能力边界

已知系数（税率、单价、固定折旧系数）与决策变量相乘采用线性或预合并表达；分段税务与跨期余额由生成器精确编码。增值税实缴/留抵和所得税盈利/新生亏损可通过符号消元或两成员 SOS1 表达，不要求无关的容量上界；其他使用 Big-M 的关系仍须具备其所需有限界。编码能力与诊断边界见[计算生成器](generators.md#统一上下界)。

## 项目评价、建设时轴与封存结果

### 项目投资评价口径

基于完整现金流序列 `CF[0..evaluation_years]` 与显式评价参数计算 NPV、IRR、静态回收期与动态回收期：

- **近零判零阈值**：IRR 求根与回收期判断采用 `max(1e-6, 1e-12 * max(|CF|))` 过滤求解浮点残差（原始现金流与 NPV 保留封存精度）；全序列位于阈值内时 IRR 记为 `degenerate`。
- **回收期状态**：仅在累计净流（或贴现累计净流）先出现实质负值后再行判断——回正时按原始年轴线性插值并标 `recovered`；未回正标 `not_recovered`；未出现实质资金缺口标 `not_applicable`（`null`，不误报为 0 年）。
- **IRR 状态集合**：严格区分 `normal`、`no_solution`、`multiple`、`degenerate`、`out_of_domain` 与 `numeric_failure`。

### 建设安排与手算时轴示例

令 `K = construction_period`、`N = operation_years`（严格等于不可变项目计算基线 `project_baseline.operation_years`）、`E = K + N`：

- `t=0` 开工并按 `construction_payments` 在 `t=0..K` 计入建设付款（投产瞬间 `t=K` 无前序运营收益）；
- `t=K+j`（`j=1..N`）归集第 `j` 个完整运营年的运行净收益；仿真运行步仅覆盖投产后连续 `N` 年（依据项目基线 `start_year` 与 `operation_years` 按公历推导，与价格 `base_year` 无关）。

**示例**：`K=1`、`N=2`、`E=3`，付款计划 `[{t: 0, ratio: 0.6}, {t: 1, ratio: 0.4}]`，建设总额 `C`，两年运行净额 `R1`、`R2`，则 `CF = [-0.6C, -0.4C, R1, R2]`，长度为 `4`。

### 运行期换新与指标口径

新建设备运行期内的日常维保、按运行量计取的变动维护与周期性部件换新/大修支出直接在装配实例 `devices.<id>.economics.maintenance[]` 中混合相加声明（详见[新建设备：建设费与混合维护费](../formats/assembly-yaml.md#新建设备construction-与混合-maintenance)），并在 `annual_operation` 中按 `fixed_om`（`annual_constant`）、`variable_om`（`interface_flow`）与 `maintenance`（`annual_series`）互斥归列。其中绑定 `kind: operating` 财税科目的维护项在发生当年计入经营支出与税前扣除；绑定 `kind: capital` 财税科目的 `annual_series` 周期大修项在发生运营年年末结算月 `12 * (K + j)` 按科目拆算可抵进项增值税，形成独立折旧资产 `maintenance:<instance_id>:<item_id>:op_year_<j>` 并自下一运营年起按科目折旧年限直线折旧，不在发生当年重复作费用全额扣除。

### 按使用的最大容量计费

已建（含虚拟购售边界）设备的单向非负功率端口配置 `max_capacity_charge` 后，按各运营公历自然月（由项目基线与公历推导，含闰年）该端口实际使用的最大瞬时功率乘以月费率逐月计费，按端口关联的 `tax_category` 计入增值税与所得税，纳入同一次优化并按运营年汇入年度净额。零费率仍记录真实月峰值与零费用；未配置时不产生月容量账单。

### 封存评价块 `financial_evaluation` 与评价视角（`perspective`）

求解获得可用解后，任务中启用了产出 `ies.financial-evaluation@1.0.0` 的主财务评价器（单次任务最多启用 1 个，按 `produces` 契约识别而非按插件 ID 绑定）时，结果以 `schema: ies.financial-evaluation`（`schema_version: "1.0.0"`）随证据封存：

| 核心字段 | 内容说明 |
|---|---|
| 评价视角声明 | `perspective`（必填非空字符串，如 `"project"` 表示项目全投资视角、`"equity"` 表示资本金视角，或插件自定义视角标识；官方财务评价器输出 `"project"`）及可选 `perspective_description`（视角说明） |
| 冻结输入回显 | `evaluation_years`、`construction_period`、`operation_years`、`currency`、`price_basis`、`base_year`、`profile_id`、`discount_rate` |
| 建设与现金组成 | `construction_total`（及单位）、`annual_fixed_om`、`construction_units`、`payments_applied`、`salvage_recoveries`、`net_cashflows` |
| 运营与税务明细 | `annual_operation`（含互斥分列 `energy_net` / `variable_om` / `fixed_om` / `maintenance` / `demand_charge` / `net`）、`monthly_demand`、`monthly_tiered_bills`、`cost_items`、`tax_cash`、`annual_net_flows` |
| 比较与评价指标 | `comparison`（含冻结来源与差额流）、`evaluation`（逐年 `rows`、`npv`、`irr`/`irr_status`、`static_payback`/`dynamic_payback` 及 `_unit`/`_status`） |

生成器优化目标与后置财务评价器视角允许不同（例如按项目全投资税后 NPV 寻优后，由资本金评价器核算股东收益）；平台在前端财务结果页与 Excel 报表中按声明视角原样展示双方事实，不作复算，也不为另一视角下的“全局最优性”背书。所有金额均以十进制字符串保留原精度。
