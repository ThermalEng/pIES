# 计算配置

计算配置相关页面包含**财务配置**、**规划配置**与**计算配置**，共同完成地区通用财税规则、优化目标与约束及求解插件选项的设置（设备的建设费、维护费、端口能源价格与最大使用容量费均在[系统建模](system-modeling.md#设备内聚经济配置economics)的设备侧栏内聚配置）。各项配置每次保存都会生成不可变修订版本（Revision），确保后续任务提交时能够精确追溯。

---

## 一、配置地区通用财务（YAML 编辑器）

在工作台打开**财务配置**，管理跨项目复用的地区通用财税预设（`FinanceProfile`）、单项目稀疏覆写（`FinanceOverrides`）与只读合并快照（`EffectiveFinanceConfig`）。页面的文本编辑区与只读快照均采用 **YAML 格式**（解析器兼容直接粘贴 JSON 文本），字段级契约见[财务 YAML 契约](../../developer-guide/zh-CN/formats/finance-yaml.md)：

1. **选择或登记地区通用财税预设（`ies.finance-profile@1.0.0`）**：
   - 在已有财税预设列表中选择并点击“引用/切换”；或使用内置地区财税模板（目前仅内置 **中国大陆 `CN-Mainland`**、**美国 `US`**、**欧盟通用框架 `EU`** 与 **通用税前 `CUSTOM`** 四类模板；`JPY`/`GBP` 仅作为结算币种，不启用日本/英国法定税制）登记并引用，也可编写/粘贴地区通用财税 YAML 文档后点击“登记”并引用到项目。当模板或自定义科目启用比例表/加速折旧（`method: "schedule"`）时，提交任务会自动校验所选生成器/算法与主财务评价器具备 `finance.schedule_depreciation` 能力。
   - **内置模板适用边界与简化假设**：
     - **中国大陆（`cn-general-industrial`）**：电力 13%，气/热/冷（`cool`）/蒸汽 9%（水须按自来水与其他水产品合同用途另行归类），日常运维 6%，设备购置 13%（若合同含加工修理修配或建筑安装服务请另建科目覆写）；城建税默认按市区 7%（县镇 5%、其他 1% 请通过项目覆盖调整），并默认启用留抵退税到账次期起扣减附加税计税依据（`deduct_credit_refunds: true`，财政部/税务总局公告 2021 年第 28 号）。
     - **美国（`us-commercial-macrs`）**：示例无池销售税 7% 仅作用于采购/建设（外售 0%，实际应按州/市及转售豁免政策覆写）；MACRS 5/7 年按半年度表计提，未自动判定特别折旧资格，期末自动回收仅按账面净值（全额折旧后为 0，不含资产处置对价与折旧追缴）；联邦所得税 21% 默认按 2017 年后一般公司普通 NOL 规则（年度抵扣上限为应税所得 80%、无限期结转，26 USC §172）配置。
     - **欧洲（`eu-commercial-vat`）**：仅提供 19% 增值税、25% 所得税的通用参数示例（非特定成员国法定综合税率）；单常数税率与月度结转不自动表达跨年税率变化（如德国 KStG §23）或季度预申报（如 UStG §18），请按目标国家实际制度覆写。
     - **跨地区时间简化**：建设进项税按付款比例集中于 `12×t+1` 月确认，年度维护集中于年末，年度企业所得税实缴等于当年应计（不含年内分期预缴与跨年汇算清缴、跨期开票差）。
   - 地区财税预设仅定义跨项目通用的财税制度：**禁止**包含具体设备造价、能源价格目录，也**禁止**引用项目具体设备实例、系统方程块或建设单元 ID。核心节包括：
     - `profile`：稳定标识 `id`、地区标签 `region`、结算币种 `currency`、财务基准年 `base_year` 与价格含税口径 `price_basis`（`tax_inclusive` 含税价或 `tax_exclusive` 不含税价，须与设备侧栏所有单价口径一致）；
     - `tax_categories`：**标准财税与折旧科目字典**，是连接设备 `economics` 与地区税制/折旧政策的唯一桥梁，按 `kind` 分为两类：
       - `operating`（经营/费用科目，用于已建端口 `energy_tariffs` / `max_capacity_charge`、新建费用化 `maintenance` 与具名收付 `cash_movements`）：声明 `display_name`、`vat_rate`、`deductible_ratio`、`credit_pool`、`cit_included`；
       - `capital`（资本化折旧科目，用于新建 `construction[]`、资本化 `annual_series` 大修与全局组合 `assets`）：声明 `display_name`、`vat_rate`、`deductible_ratio`、`credit_pool` 与 `depreciation`（支持直线折旧 `{method: "straight_line", life_years, residual_ratio, salvage_recovery}` 与法定比例表/加速折旧 `{method: "schedule", rates, residual_ratio, salvage_recovery}`）；
       - 当 `vat_rate` 为 `"0"` 时 `credit_pool` 必须为 `null`；当 `vat_rate > 0` 且 `deductible_ratio > 0` 时必须指向已声明的 `credit_pools` ID；当 `vat_rate > 0` 且 `deductible_ratio == 0` 时可指向抵扣池（如增值税不可抵扣普票）或设为 `null`（如美国无抵扣池销售税）。
     - `credit_pools`：增值税共享留抵池（`opening_credit`、`receivable_policy: end_receivable`、`refunds`）；
     - `surtaxes`：派生附加税映射（如城建税、教育费附加），按 `base_pool`（引用抵扣池）或 `base_from`（引用上游税源，二选一互斥）构成无环依赖图（DAG）；
     - `income_tax`：企业所得税全局规则（`enabled`、`rate`、`loss_carryforward_years`、`opening_losses`）。**账面直线折旧与期末残值回收严格独立于 `income_tax.enabled`**：关闭所得税仅跳过折旧抵税与税额计算，不改变资产年末账面净值及期末残值自动回收金额；
     - `net_cashflows`（可选）：地区通用纯税后净现金项（无则写 `{}`）。
2. **项目财务覆盖（`ies.finance-overrides@1.0.0`，可选）**：
   - 常规项目直接引用地区财税预设即可零覆盖运行（仅保留空覆盖文档）。
   - 当当前项目存在差异化城建税档位（如市区 7% 改县镇 5%）、期初留抵税额、项目专属 `tax_categories`（如定制 8 年折旧大修科目）或需要引用具体设备实例的项目级全局收付公式（`amounts`、`cash_movements`、`assets`、`net_cashflows`，如按装机功率垫付的流动资金或存量设备增量运维费，详见[命名金额、支付与资产](../../developer-guide/zh-CN/formats/finance-relations.md)）时，在“项目覆盖”YAML 编辑器中编写稀疏覆盖并保存；点击“清空覆盖”可还原为纯地区财税预设合并。
   - 项目覆盖禁止修改 `currency`、`base_year` 与 `price_basis`，禁止删除财税预设已有科目或改变已有科目的 `kind`。
3. **核对只读有效财务配置（`ies.effective-finance-config@1.0.0`）与规划联动**：
   - 合并结果以只读 YAML 展示。修改地区财税预设或项目覆盖后，请重新核对并保存**规划配置**及设备侧栏引用的 `tax_category`；当规划目标选用 `system.after_tax_npv` 或引用 `amounts` 金额约束时，求解器与主财务评价器会共享同一份有效财务配置与折旧/税制规则，确保优化目标与事后财务评价口径严格一致。

*(提示：能源固定单价、分时序列与按月梯度计价均直接在**系统建模**的已建设备侧栏配置，分月典型日分时电价请在**数据管理**通过 `ies.data_generator.monthly_tou` 生成全运营期序列后再绑定；日常与指定年大修维护费直接在新建设备侧栏配置，无需在财务配置中维护设备单价或电价目录。)*

---

## 二、规划配置与系统技术方程

1. **规划目标**：选择最大化或最小化并填写目标表达式；执行全周期税后净现值优化时，选择最大化并填入保留完整目标 `system.after_tax_npv`。普通标量财务目标可直接引用设备内聚财务分量标识符（例如 `<instance_id>__construction`、`<instance_id>__construction__<item_id>`、`<instance_id>__maintenance`、`<instance_id>__maintenance__<item_id>`、`<instance_id>__<interface_id>__energy_purchase` / `energy_sale` / `max_capacity_charge`，详见[规划表达式中的财务分量标识符](../../developer-guide/zh-CN/formats/assembly-yaml.md#规划表达式中的财务分量标识符)）或命名金额。
2. **规划变量**：逐项添加需要优化的容量或参数变量，填写变量名、选择设备实例及技术参数，并按需填入上下界十进制数值（留空表示不设该侧项目边界，不自动补零或设默认值）。
3. **可选建设单元（`construction_units`）**：常规无固定入场费的连续容量规划无需配置。当新建设备存在非零固定建设费 `fixed > 0` 或正的最小起建门槛（半连续区间 $\{0\} \cup [L, U]$）时，可在完整 YAML 中声明 `construction_units`（`mode: optional` 或 `mandatory`）；归属 `optional` 单元的新建设备在未选建（$z = 0$）时其全部 `construction[]` 与 `maintenance[]` 费用自动归零，且其已连接外部端口流量必须归零（详见[建设激活目标语义](../../developer-guide/zh-CN/formats/assembly-yaml.md#建设激活目标语义)）。
4. **规划约束与逐步/金额/分期关系**：需要额外经济或技术限制时可添加约束；除常规标量关系（`scalar_relation`）外，还支持逐步端口约束（`step_relation`）、金额预算约束（`amount_relation`）以及**分期聚合与期末状态约束（`period_relation`）**（可在表单中选择作用域 `scope`：`each_operation_year` 逐运营年、`each_tax_month` 逐税务月或留空表示全运营期，也可切换至“完整 YAML 文档”编辑，参见[逐步技术约束](../../developer-guide/zh-CN/formats/assembly-yaml.md#逐步技术约束)、[金额引用约束](../../developer-guide/zh-CN/formats/assembly-yaml.md#金额引用约束)与[标准建模配方](modeling-recipes.md)）。`period_relation` 严格校验物理量纲守恒，并在每期的 `initial` 读数上取该期第一步的真实前置状态（仅全局第 0 步取模型声明初始值，第 2 年/第 2 月起取上期最后一步状态）。系统会自动保留表单未展开的合法字段。
5. **系统技术方程（可选）**：如需声明跨设备能量分配、来源账户或输出系统辅助序列，可在“系统技术方程”编辑器填写 `system_equations` 与 `outputs` 片段并保存至草稿（参见[网络边界与系统方程](../../developer-guide/zh-CN/formats/network-relations.md)）。
6. 点击“保存规划配置”生成新修订号。

使用官方生成器时，不必仅为增值税和所得税的正负分段设置人工容量上限；设备技术关系及其他财务约束仍按其必要边界检查。长周期任务达到时限后若已有可行方案，可在结果页查看和评价；“已有可行解”不代表容量已证明最优，最优界或 Gap 无证据时显示 `—`。

---

## 三、计算配置（12 字段契约、阶段插件目录与并联评价器）

打开**计算配置**页设置本次求解的执行方案（**本页不包含评价年限、折现率或数据生成器配方**——数据加工与外推统一在**数据管理**页通过数据生成器完成，评价年限与折现率在提交任务时确认）。计算配置采用 **12 个必需顶层字段** 的单向流水线契约（含分槽 `options` 与并联 `evaluators[]`）：

### 表单编辑与完整 YAML 文档双视图

计算配置页顶部提供**表单编辑**与**完整 YAML 文档**双视图切换（与规划配置页保持一致，YAML 1.2 原生兼容直接粘贴 JSON，避免在表单下方重复展示高级参数文本框）：

- **表单编辑**：上半区配置基础计算参数（`mode`、`precision`、`time_limit_seconds`、`seed` 与 `outputs` 勾选）；下半区自动加载 `/api/ecosystem/stage-catalog`，统一展示当前账号已安装并启用的就绪算法插件（官方套件插件与第三方插件完全平权）：
  - **分步模式（求解包生成器 `generator` + 求解器 `solver`）或一体化模式（`algorithm`）**：二选一互斥；选定生成器或求解器后，表单会展示其声明的数学模型能力（`math_model`，含问题类型、必需/条件求解能力或求解器支持范围），并在两者同时选中时提供即时的**数学能力匹配提示**——若求解包契约或必需数学能力不匹配则给出错误提示；若生成器声明了条件求解能力（如 `sos1`）而所选求解器未声明支持，则给出**非阻断提醒**（不含对应特性的项目仍可正常保存并求解，实际产出含该能力的求解包将在求解前被精准拦截）。选定插件后，下方按其声明的 `parameters_schema` 渲染标量输入（带 `unit` 物理单位标注）与结构化绑定表单并同步至 `options`（分槽结构为 `{"generator": {...}, "solver": {...}}` 或 `{"algorithm": {...}}`）。
  - **对象与数组参数**：对未声明绑定标注的通用对象/数组参数，点击“在 JSON 中编辑”即可就地展开双向同步的行内编辑器，也可点击“在 YAML 文档中查看”切换至完整 YAML 视图；对带细虚线下划线标注的参数路径或字段标签，悬停或聚焦即可查看双层工程说明。
  - **并联评价器（`evaluators[]`）与通用 Schema 驱动绑定**：可添加 `0..N` 个后置评价插件（其中产出主财务契约 `ies.financial-evaluation@1.0.0` 的主财务评价器单次任务最多启用 **1** 个，如官方财务评价 `ies.evaluator.finance@1.3.2` 或第三方主财务评价器；通用 `ies.evaluation-report@1.0.0` 评价器数量不限；空数组 `[]` 表示跳过评价直接交付标准工程解与步曲线），每项独立配置 `parameters`：
    - **运行前指标透明预览**：若评价器声明了静态 `indicators[]`，选定或添加评价器后页面直接展示其将产出的指标名称与物理单位（只读展示，不设逐指标开关或阈值）。
    - **参数预设与参考因子预设（Copy-on-Pick 值拷贝）**：若插件声明了 `parameter_presets[]` 或 `factor_presets[]`，可一键将预设值直接拷贝到当前项目配置；配置中仅保存具体数值与单位，不保留指向插件预设的运行期引用，插件后续升级不会改变已保存项目配置。
    - **画布实体、端口与动态因子绑定**：若插件在 `parameters_schema` 中声明了 `project_reference`、`factor_reference` 或 `data_reference`（`evaluator` / `algorithm` 通用），表单自动按约束筛选当前项目画布中的设备/端口，并支持在**常数值**与**动态项目数据集列**（仅支持 `data_full`，严禁引用 `data_raw`）间切换，按端口与目标乘积量纲自动过滤兼容列；仍被引用的数据集受删除保护（`409 DATA-DAG-002`），并在项目克隆与离线包导出/导入时自动闭环重映射。
- **完整 YAML 文档**：用于直接编辑完整 12 字段计算配置（包括自定义 `outputs`、未列于目录的插件精确引用或原始 `options`），双向同步回表单并支持直接保存。

### 官方基础插件与可替换示例插件

首次冷启动默认离线安装的官方基础插件包括：

- **数据生成器（`data_generator`，在「数据管理」页使用）**：`ies.data_generator.sample_load@2.0.0`（典型负荷参数化合成器）、`ies.data_generator.tou_tariff@3.0.0`（分时电价参数化合成器，支持自定义半小时粒度时段、负电价与保存期 24h 完整性校验）、`ies.data_generator.monthly_tou@2.0.0`（分月典型日全期电价展开生成器）、`ies.data_generator.naive@2.0.0`（周期循环展开生成器，支持按天/周/年逐周期倍增）、`ies.data_generator.seasonal_joint@2.0.0`（季节性多列联合数据生成器）、`ies.data_generator.resample@2.0.0`（跨分辨率时间序列重采样生成器）、`ies.data_generator.formula@1.0.0`（公式数据生成器）；
- **计算与评价阶段插件（在「计算配置」页使用）**：
  - `ies.generator.milp@1.0.0`（求解器无关的标准 MILP 求解包生成器，声明 `problem_type: milp` 与条件能力 `sos1`，直接消费自包含项目设备节点与冻结数据版本，输出纯标准 SI `problem.mps`、`variable_map` 与实例 `math_model`，支持设备内聚经济建模、凸/非凸按月梯度计价、最大使用容量费、混合维护费、法定比例表/MACRS 加速折旧、无抵扣池销售税与自动期末残值回收；无求解器私有参数）；
  - `ies.solver.highs@1.16.3`（HiGHS 数学求解器，声明支持 `lp`/`milp` 与 `sos1`，从标准 `problem.mps` 自主识别互补互斥结构与整数列，提供 `options.solver.strategy: "auto" | "off"` 动态求解策略开关，默认 `"auto"`）；
  - `ies.evaluator.finance@1.3.2`（主财务评价器，直接消费自包含节点事实，支持比例表/MACRS 加速折旧与多地区多币种财税模板，与求解包生成器保持全量手算口径一致）。

> 自 `2.0.0` 起，镜像升级重启会自动增量收敛未禁用的官方内置插件（不复活管理员已手动停用的制品）；升级至 `2.2.0` 时，平台还会自动将可编辑项目中的旧官方生成器 `ies.generator.highs_milp` 平滑迁移至 `ies.generator.milp@1.0.0`（并在求解器对齐 `ies.solver.highs@1.16.3` 时将旧 `acceleration.mode: "off"` 迁入 `options.solver.strategy: "off"`）。详见[版本升级与开放生态排查](administration-and-troubleshooting.md#版本升级与开放生态排查)。

此外，还可在市场或本地引入官方可替换示例插件（全部遵循零私有 SDK 的纯命令行与文件契约）：

- `ies.solver.highspy_ref@1.2.0`（`solver`）：基于 `requirements.txt`（`highspy==1.16.1`）直接消费标准 `.mps` Solver Bundle 的极简参考求解器，声明支持 `lp`/`milp`（**不含 `sos1`**），可用于验证生成器与求解器的多对多解耦及条件能力拦截机制；
- `ies.algorithm.economic_dispatch`（`algorithm`）：带 `iterations.jsonl` 收敛记录的一体化经济调度参考算法；
- `ies.evaluator.carbon@1.0.0`（`evaluator`）：运行碳排放与三口径绿电比例评价器（绿电占总用电比统一以园区净用电边界——含末端负荷、热泵/电制冷等电转换设备及储能损耗——为分母；未显式配置 `renewable_devices` 时仅自动识别官方光伏/风电原型或节点 `extensions["ies.prototype_tags"]` 含 `renewable` 标签的设备，早期未透传标签的既有项目可显式绑定 `renewable_devices`；本地自发自用绿电采用逐时同步口径，不追踪储能跨步绿电再外送，检测到非同步外送时自动在摘要、披露表及 `extensions["ies.green_accounting"]` 给出警示），默认自动归集已建外购端口 Scope 1+2 排放并内置带年份标注的官方因子预设，同时支持 `emission_bindings` 覆盖、`excluded_ports` 剔除、`allow_export_offset` 外送抵扣与动态排放因子列，输出双语自描述评价报告（`ies.evaluation-report@1.0.0`）；
- `ies.evaluator.reliability@1.0.0`（`evaluator`）：突发停电孤岛保供与关键负荷失电校核评价器，读取正常调度解真实前置储能量并支持独立 `emergency_min_soc` 应急放电下限，遍历停电窗口计算最差连续保障时长与缺供电量（EUE）；启用严格快速失败校验——每个已建关键负荷设备必须命中配置的 `load_variable_ids` 已供功率序列（仅命中 `unserved_variable_ids` 不满足匹配要求，但常规未供功率仍计入关键负荷总需求），且每个已建正容量备用储能必须解析到有效放电功率属性（不静默漏计、不回退为无穷大放电功率）；
- `ies.evaluator.financial_sensitivity@1.0.0`（`evaluator`）：固定装机、原调度下的免重求解财务敏感性评价器，复用同源前向财税计算核重算造价/运维/能源单价/折现率单因素龙卷风与二维税后 NPV/IRR 矩阵；
- `ies.evaluator.multi_tenant_ledger@1.0.0`（`evaluator`）：多用户绿电直连与共享储能分账评价器，执行零洗绿期初归属、默认 Pro-rata 同比例出库（及可选 `green_priority` 对照）与 688 号文按户负荷占比认领，并输出年末分源库存结转对账表（参见[配方 6](modeling-recipes.md#配方-6多用户绿电直连共享储能防洗绿与-688-号文分户账单)）；
- `ies.evaluator.sample_carbon@1.3.0`（`evaluator`）：极简网格购电碳排示例评价器（旧混合评价器 `ies.evaluator.carbon_reliability@1.3.0` 已在市场下架并拆分为上述独立的 `carbon` 与 `reliability` 评价器）。

| 字段 | 填写说明 |
|---|---|
| 计算模式（`mode`） | 例如 `planning` |
| 求解包生成器 / 求解器 / 一体化算法 | 分步模式选填精确版本引用（`algorithm` 置 `null`）；一体化模式选填 `algorithm`（`generator`/`solver` 置 `null`） |
| 计算精度（`precision`） | 必选：`low`、`medium` 或 `high`（无默认选择） |
| 时间限制（秒） | 求解器内部运行上限（新建项目默认按部署配置初值填入） |
| 随机种子（`seed`） | 可留空（提交 `null`）或填整数 |
| 输出请求（`outputs`） | 必填 JSON 数组（如 `["solution", "metrics"]`） |
| 并联评价器（`evaluators`） | JSON 数组（可为 `[]`），每项 `{evaluator, parameters}`；单次任务最多 1 个主财务评价器（`ies.financial-evaluation@1.0.0`），通用评价报告插件不限 |
| 分槽选项（`options`） | 可选 JSON 对象，分步模式按 `{"generator": {...}, "solver": {...}}`、一体化模式按 `{"algorithm": {...}}` 分槽传递 |

填写完成后点击“保存计算配置”，界面会显示当前最新修订号（例如 `v1`）。若计算配置尚未保存，后续项目校验将会提示阻断错误，且无法提交计算任务。

下一步阅读[校验与任务](validation-and-tasks.md)。
