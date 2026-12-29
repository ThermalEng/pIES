# Solver Bundle

> 契约标识：`ies.solver-bundle`；`schema_version`：`"1.0.0"`；生产者：`GeneratorProvider`；消费者：`SolverRuntime` 与 `ResultAdapter`

Solver Bundle 是计算生成与进程隔离执行之间的不可变交接包：生成器将已校验的装配、配置、物化序列与财务规则编译为求解器输入文件和结构化运行命令；运行时只负责按命令安全执行并采集结果，使“数学构模”和“安全进程控制”彻底解耦。

## 目录结构与 Manifest

```text
solver-bundle/
├── bundle.yaml
├── input/
│   ├── problem.mps
│   ├── parameters.json
│   └── parameters.jsonl
└── output/
```

`bundle.yaml` 声明包元数据、产出的公开求解契约标识、规范输入相对路径清单与允许写入的输出声明（`output/` 在生成期为空目录，任意声明消费该公开契约的 `solver` 容器均可接入执行，不再写死特定求解器或适配器 ID）：

```yaml
schema: ies.solver-bundle
schema_version: "1.0.0"

bundle:
  generator: ies.generator.highs_milp@1.4.2
  contract: ies.solver-bundle.mps@1.0.0

inputs:
  - path: input/problem.mps
    media_type: application/mps
  - path: input/parameters.json
    media_type: application/json
  - path: input/parameters.jsonl
    media_type: application/x-ndjson

outputs:
  - path: output/primal_solution.json
    media_type: application/json
    required: true

extensions: {}
```

### MPS 原生互斥与结构提示

`problem.mps` 可包含标准两成员 SOS1 节：每组至多一列非零，成员允许无有限上界。含此节的模型须由支持 SOS1 或等价精确分支的求解器执行；不支持时应明确报错，不得忽略约束。官方求解器在同一容器内处理 `x = 0` 或 `y = 0` 的完整分支，只有满足全部原生 SOS1 的主解可以交付；`off` 仅关闭可选结构加速，不取消 MPS 自身约束。列值仍按原始 `COLUMNS` 顺序输出。

官方可选 `input/acceleration.json` 使用 `ies.solver-acceleration@1.0.0`，以原始 MPS 的 0-based 行列位置描述经核验的有限界互斥族、按全局/逐步分类的非互斥整数列，以及可选的全局连续规划列 `global_continuous_cols`。这些列提示用于构造初始可行候选，不增加模型约束。临时固定的上下界与整数性必须恢复；候选须通过原模型检查，受限候选不构成全局最优证明。

自 `2.2.0` 契约扩展起，`bundle.yaml` 可选携带 `math_model` 实例特征段（`problem_type`、`required_capabilities`、可选成对的 `structure_hints_path` / `structure_hints_schema` 与可选规模统计 `stats`），并支持以通用求解器无关的 `input/model_structure.json`（`ies.model-structure@1.0.0`，含互斥 `complementarity_families`、非互斥整数列分组 `integer_groups`、`global_continuous_cols` 与可选非零 `column_scale_exponents`）替代求解器专属加速提示。无显式整数/二元列但包含 `SOS1` 节时，`problem_type` 必须标为 `milp` 且 `required_capabilities` 必须包含 `sos1`。凡在 `plugin.yaml` 声明了 `math_model` 的生成器，在产出 `bundle.yaml` 时必须提供实例 `math_model`。

### 分块内容与生命周期

Bundle 内输入与输出文件统一采用可重复按块读取的只读内容协议（`Content.iter_chunks() -> Iterator[bytes]`），避免在生成、检查点持久化、运行时复制与结果适配过程中把大文件整包拼装进内存：

| 阶段 | 所有权与交接语义 |
|---|---|
| 生成期 | 生成器产出确定性只读内容；生成检查点与对象引用提交完成后，应用层以持久化对象引用替换生成期来源并释放构模缓冲 |
| 运行时 | 按块将输入从对象存储复制到隔离目录；进程结束后先通过持久化接收接口落盘执行检查点，确认后再清理临时目录 |
| 结果适配与导出 | 通过同一只读内容协议读取解与回执；发布最终证据时复用既有对象引用 |

## 容器执行隔离与职责边界

- **断网容器与无 Shell 约束**：`solver` 容器经 `job_runner` 以 `--network=none`、只读挂载 `/work/in` 与独立 CPU/内存限额拉起，禁止 Shell 字符串拼接、`..` 路径逃逸与任意命令注入。
- **执行回执（`ExecutionReceipt`）与 0-based 列序契约**：无论成功或失败均记录尝试、求解插件版本、起止时间、退出码或信号及容器限额/OOM 状态；进程退出码为 `0` 仅代表容器正常退出，求解器输出的 `primal_solution.json` 列值数组必须严格按 `input/problem.mps` 的 **0-based 原始列顺序**排列。
- **内置 HiGHS 结构加速与通用还原边界区分**：官方 `ies.generator.highs_milp@1.4.2` 默认开启 `on_demand_mutex` 结构加速（可通过 [CalculationConfig](calculation-config.md) `options.generator.acceleration.mode = "off"` 显式关闭）；**松弛互斥后的原模型约束容差核查仅属于官方内置 `ies.solver.highs`（`ies-highs-solver`）`on_demand_mutex` 内部质量控制**（不对未改写原模型或第三方求解器重验算，详见[计算生成与求解](../modules/engines.md#求解器内建结构加速官方内置-highs-质量控制)）。`backend` 极简子进程中的通用 `ResultAdapter` 只负责按 `variable_map`（`input/parameters.json` + `input/parameters.jsonl`）忠实还原业务单位标准工程解，**不对第三方 `solver` 执行重新验算**。

## 通用变量映射与参数记录

`generator` 与 `backend` 极简子进程还原层通过元数据头 `input/parameters.json`（声明 `schema: ies.variable-map`、`schema_version: "1.0.0"`，保存汇编标识、目标线性换算 `objective_scale` 与 `objective_offset` 及单位、列数、请求输出、精度、种子及记录文件相对路径；统一按 `business_value = scale * raw_value + offset` 执行显式线性单位换算，`scale` 为非零有限数）和有序 NDJSON 记录文件 `input/parameters.jsonl` 传递 0-based 求解列位置与变量/来源声明。

`input/parameters.jsonl` 按以下顺序写出 JSON 数组记录（所有位置与表达式 ID 从 `0` 起按内部槽位索引，同类记录不可交换顺序）：

| 记录标签与元素 | 含义 |
|---|---|
| `column_names, [name, ...]` / `row_names, [name, ...]` | 按实际求解列/行顺序分批记录名称表 |
| `expression, id, constant` / `terms, [[col, coeff], ...]` / `expression_end` | 冻结仿射表达式（适配器按项原顺序求值，一份结果供多处复用） |
| `units, [[col, unit, scale, offset], ...]` | 可发布变量的求解列位置、业务单位及显式线性换算系数（`business_value = scale * primal + offset`） |
| `component, identity, unit, caliber, expression_id` | 财务分量与共享表达式关联 |
| `facts, object` | 结构化财务事实骨架（金额节点以 `{expression: id}` 引用） |
| `series, object` / `positions, [col, ...]` / `fixed_values, [val, ...]` / `affine_values, [[const, col0, coeff0, ...], ...]` / `series_end` | 设备或系统步序列精确元数据（含线性换算 `scale` 与 `offset`）与完整连续 `step` 对应存活列位置、预解消元固定原值或精确仿射代换公式（三类记录可交错出现，统一按相同线性换算还原） |
| `sources, object` / `source_group, ...` / `targets` / `indices` / `source_group_end` | 模型来源表与按分组压缩的行列索引映射 |

## 步序列结果映射

配套生成器在建立变量时登记设备序列精确元数据 `{series_id, instance_id, variable_id, unit, scale, offset}`（仅允许可选 `extensions` 扩展对象，拒绝未知核心字段）及按 `step=0..n-1` 排列的实际求解列位置。`series_id` 为本次 Bundle 共享的唯一不透明标识；`ResultAdapter` 据此恢复业务单位的 `ComputeResult.outputs.series`，不按列名反向猜测实例或时步。

## 系统序列映射

装配声明 `outputs.system_series` 时，生成器通过相同记录机制声明 `{series_id, block, variable, unit, scale, offset}`（仅允许可选 `extensions` 扩展对象）及列位置（与设备序列共享 `series_id` 唯一命名空间）；适配器恢复为 `ComputeResult.outputs.system_series`，在公共目录及导出中通过 `kind: "system"` 明确区分（参见[求解步序列读取](../contracts.md#求解步序列读取)）。

## 同次解财务事实映射

在启用 `solution` 输出、取得可用主解且 `evaluators[]` 配置了主财务评价器（如官方 `ies.evaluator.finance@1.3.2`；`evaluators: []` 时跳过评价）时，由该评价器结合冻结财务表达式产出并封存 `financial_facts`（而非由 `backend` 通用 `ResultAdapter` 生成；配套当前契约版本规则见[冻结契约基线与项目包依赖](../file-formats.md#冻结契约基线与项目包依赖)）：

| 字段 | 完整结构与业务语义 |
|---|---|
| `currency` | 冻结财务币种，所有金额为十进制字符串 |
| `construction_total` / `annual_fixed_om` | 实际含税建设总额（全部新建实例 `construction[]` 之和）与年度固定运维金额（`maintenance[]` 中 `annual_constant` 项含税年总额） |
| `construction_units` | `[{unit_id, instance_id, mode, built, scales: [{planning_variable_id, value, unit}]}]`；`built` 为同次解布尔建设状态，`scales[].value` 为业务单位数值（JSON number） |
| `payments_applied` | `[{t, ratio, amount}]`（保留同 `t` 多笔付款） |
| `salvage_recoveries` | `[{asset_id, instance_id, component, item_id, t, amount}]`，按 `(t, asset_id)` 排序（封存启用 `salvage_recovery: true` 的 `capital` 资产在 `t = evaluation_years` 自动回收的期末账面净值现金流入，已计入 `annual_net_flows[evaluation_years]`；`component` 取 `"construction" \| "maintenance" \| "composite_asset"`，全局组合资产的 `instance_id` 与 `item_id` 为 `null`，无回收项时输出 `[]`） |
| `net_cashflows` | `[{id, t, direction, amount}]`，按 `(t, id)` 排序 |
| `annual_operation` | `[{financial_year, energy_net, variable_om, fixed_om, maintenance, demand_charge, net}]`；各费用列严格互斥且不重复扣减：`energy_net` 为端口能源购售含税净收入（`energy_sale` 减 `energy_purchase`，保留负电价月内带符号结算），`fixed_om` 仅汇总 `annual_constant` 维护项，`variable_om` 仅汇总 `interface_flow` 维护项，`maintenance` 仅汇总 `annual_series` 指定年维护/大修当期含税支出，`demand_charge` 汇总端口 `max_capacity_charge`，`net = energy_net - variable_om - fixed_om - maintenance - demand_charge` |
| `monthly_demand` | `[{instance_id, interface_id, calendar_year, calendar_month, financial_year, peak_power, peak_unit, rate, charge}]`，按 `(instance_id, interface_id, calendar_year, calendar_month)` 排序（`rate` 与 `charge` 统一采用冻结 `price_basis` 原始合同口径，严格满足 `peak_power * rate == charge == cost_items.raw`；按 `tax_category` 折算后的含税实际结算额 `gross` 与增值税拆分封存于同月 `cost_items` 并汇入 `annual_operation[].demand_charge`） |
| `monthly_tiered_bills` | `[{instance_id, interface_id, direction, calendar_year, calendar_month, financial_year, total_quantity, quantity_unit, tiers: [{tier_index, quantity, rate, charge}], total_charge}]`，按 `(instance_id, interface_id, calendar_year, calendar_month)` 排序（`tier_index` 从 `0` 起，`tiers[].rate`、`tiers[].charge` 与 `total_charge` 统一采用冻结 `price_basis` 原始合同口径，严格满足 `quantity * rate == charge` 及 `sum(tiers[].charge) == total_charge == cost_items.raw`；含税结算额 `gross` 与增值税拆分封存于同月 `cost_items` 并汇入 `annual_operation[].energy_net`；未使用时输出 `[]`） |
| `tax_cash.vat` | `[{pool, month, output_tax, deductible_input, paid, refund_claimed, refund_arrived, carry, receivable}]`（按池及月 `1..12E` 记录） |
| `tax_cash.vat_categories` | `[{tax_category, pool, month, output_tax, deductible_input}]`（按财税科目记录确认额，不拆摊池实缴） |
| `tax_cash.refunds` | `[{pool, period, arrival_period, amount}]` |
| `tax_cash.income` | `[{year, taxable_base, loss_used, loss_generated, loss_expired, assessed}]`（每年 `1..E` 一行；`income_tax.enabled: false` 时各年 `assessed` 等金额固定为 `"0"`） |
| `tax_cash.depreciation` | `[{tax_category, base_from, year, amount}]`；`base_from` 使用稳定资产标识（设备建设项为 `construction:<instance_id>:<item_id>`，第 `j` 个运营年发生的资本化大修项为 `maintenance:<instance_id>:<item_id>:op_year_<j>`，全局组合资产为其 `<asset_id>`），账面折旧独立于 `income_tax.enabled` 开关 |
| `tax_cash.loss_balances` | `[{vintage_id, year, last_usable_year, amount}]` |
| `annual_net_flows` | 按 `t=0..evaluation_years` 排列的完整税后现金流 |

### 关联维护金额与分列互斥协议

新建设备 `economics.maintenance[]` 中的三类维护项均通过冻结仿射表达式节点求值恢复为十进制字符串，并在 `annual_operation` 中按形态一对一互斥归列（`annual_constant` → `fixed_om`、`interface_flow` → `variable_om`、`annual_series` → `maintenance`），各自按绑定的 `tax_category` 进入增值税抵扣池与当期费用或资本化折旧路径，绝不在 `annual_operation` 列间或现金流中重复扣减；`net_cashflows[].amount` 与 `salvage_recoveries[].amount` 同样复用冻结表达式节点，保证与主规划模型同源一致。

## 关系事实映射

设备费用明细、扩展财务关系及[评价比较](../contracts.md#评价范围与冻结基准)在 `financial_facts` 中封存以下同次解结构（按身份与期间排序，未启用项输出 `[]`）：

| 字段 | 结构与语义 |
|---|---|
| `cost_items` | `[{instance_id, component, item_id, interface_id, tax_category, axis, period, raw, gross, deductible_input, output_tax, net_basis, net_revenue, unit}]`（设备与端口收支的标准审计台账，已计入上述总分量金额中，绝不额外重复扣减现金）：<br>• `component` 固定取五值闭合枚举：`construction`（`item_id` 为建设项 ID，`interface_id: null`，`axis: "scalar"`、`period: 0`）、`maintenance`（`item_id` 为维护项 ID，`interface_id: null`，`axis: "financial_year"`、`period: K+1..E`）、`energy_purchase` / `energy_sale` / `max_capacity`（`item_id: null`，`interface_id` 为计费端口 ID，`axis: "tax_month"`、`period: 12K+1..12E`）；<br>• 支出类分量（`construction`、`maintenance`、`energy_purchase`、`max_capacity`）填写 `raw`、`gross`、`deductible_input`、`net_basis`，并将 `output_tax`、`net_revenue` 置为 `"0"`；收入类分量（`energy_sale`）填写 `raw`、`gross`、`output_tax`、`net_revenue`，并将 `deductible_input`、`net_basis` 置为 `"0"`（负电价月份保留带符号月度结算额） |
| `amounts` | `[{id, axis, unit, values: [{period, value}]}]`（`scalar` 的 `period` 为 `0`） |
| `cash_movements` | `[{id, axis, period, direction, tax_category, raw, gross, deductible_input, net_basis, output_tax, net_revenue, payments: [{at, ratio, amount}], end_unpaid}]`（期内付款进入 `annual_net_flows`，期外归入 `end_unpaid`） |
| `assets` | `[{id, tax_category, basis, capitalized_at, available_from, book_values: [{year, value}]}]`（统一覆盖自动形成的 `construction:<instance_id>:<item_id>`、`maintenance:<instance_id>:<item_id>:op_year_<j>` 以及全局组合 `<asset_id>`；各年度折旧额归入 `tax_cash.depreciation`，`book_values` 记录年末账面净值且不受 `income_tax.enabled` 影响） |
| `tax_cash.derived` | `[{surtax_id, axis, period, assessed, payment_period, paid}]`（实际支付按 `payment_period` 进入现金流） |
| `comparison` | `{mode}`；`reference` 附 `{baseline_source, comparability, facts}`；`difference` 另附 `baseline_net_flows` 与 `evaluation_net_flows`（保持候选 `annual_net_flows` 不被覆盖） |

### 税额引用与封存字段

财务 `kind: tax` 引用及基准 `kind: tax` 选择器严格按照以下映射读取同次封存 `financial_facts`：

| `source` 类别 | `measure` | 封存路径与字段 | 轴与取值期间 |
|---|---|---|---|
| 增值税抵扣池 | `output_tax` / `deductible_input` / `paid` / `refund_confirmed` / `refund_received` / `credit_balance` / `receivable` | `tax_cash.vat[pool=id, month=p].output_tax` / `.deductible_input` / `.paid` / `.refund_claimed` / `.refund_arrived` / `.carry` / `.receivable` | `tax_month`（月 `p`） |
| 企业所得税 | `taxable_base` / `loss_used` / `assessed` / `paid` | `tax_cash.income[year=y].taxable_base` / `.loss_used` / `.assessed`（`paid` 同映射至 `.assessed`） | `financial_year`（评价年 `y`） |
| 附加税/派生税 | `assessed` | `tax_cash.derived[surtax_id=id, period=p].assessed` | 本规则轴（应计期 `p`） |
| 附加税/派生税 | `paid` | `tax_cash.derived[surtax_id=id, payment_period=p].paid` | 本规则轴（支付期 `p`） |

## 构模来源映射

内置生成器与适配器通过 `schema: ies.model-sources`（`schema_version: "1.0.0"`）传递模型构模溯源：

| 字段 | 含义 |
|---|---|
| `sources` | 不透明来源 ID → `{kind, location, domain: {kind, count, index?}, inputs, outputs, depends_on}` |
| `groups` | `[{source, role, axis, targets, indices}]`（`role` 以 `row:` / `column:` 区分，等差索引压缩为 `{start, stride, count}`） |
| `outputs` | `[{path, sources}]`，关联结果字段路径与上游来源 ID |

请求 `solution` 且有解时发布为 `ComputeResult.outputs.model_sources`；构模转换阶段发生预期限制或失败时，通过 `TASK-SOLVE-001` 的 `context.model_source` 携带定位上下文。
