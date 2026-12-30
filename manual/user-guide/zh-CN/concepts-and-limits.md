# 概念、单位与当前限制

## 常见“版本”概念区分

| 概念 | 含义与用途 |
|---|---|
| 产品版本 | pIES 软件发行版本（当前 `2.0.0`），用于判断可用界面功能与报告问题 |
| 项目草稿 | 当前工作区中的可编辑内容；自动保存仅更新草稿，不会形成永久版本 |
| 项目版本 | 在“版本历史”主动固化或提交计算时生成的不可变设计基线，用于历史回溯与恢复 |
| 数据集版本 | 数据文件每次上传校验形成的不可变版本；同一数据集可被多个设备或端口同时引用，已引用的版本不会随后续上传自动切换 |
| 计算配置修订 | “计算配置”或“规划配置”每次保存生成的新修订，任务提交时按选中修订冻结 |
| 计算快照与证据 | 任务提交瞬间固化的全部输入与求得结果的唯一依据 |
| 生态制品（单活动版本） | 全局模型或算法插件采用 Plan B 单活动版本策略：同 ID 在本实例仅维护当前唯一有效修订/版本，公开市场用 `<publisher>.*` 命名，个人草稿用 `user.<ns>.*` |

## 单位与时间规则

- **单位规范**：功率常用 `kW`、能量常用 `kWh`（综合能耗标准煤当量支持按 GB/T 2589—2020 定义的能量单位 `kgce` / `tce`，归属能量量纲，不可与 `tCO2` 等质量单位混算）、温度常用 `°C`、比例在界面表单以百分数显示（如 `8%` 填入 `8`）、金额遵循项目创建时选定的单一币种（不支持同一项目自动换汇）。请勿把单位文字写进纯数值框，或在数据上传时混用功率与能量单位。
- **时间基准**：项目本身不设时区；设备数据与能源价格上传统一使用从 `step=0` 连续递增的标准 step CSV（`ies.device-data`），直接绑定设备或电价仅接受覆盖全运营期公历总步数的 `data_full`（原始典型日/周/年曲线请以 `data_raw` 上传并经数据生成器展开）。全年点数由项目创建时选定的运行起始年按实际公历推导（闰年自动包含 2 月 29 日）。

## 财务评价和 IRR

- 项目评价采用覆盖建设期与运营期的完整含税现金流，支持对已冻结基准执行对比分析（`difference` 模式下双方各自按自身税务规则计税后再作差，不对差额重新套用税率）。
- 仅配置含税价格或展示税目标签并不代表启用税务计算；需要计税时须在地区通用财税预设（`FinanceProfile`）或项目覆盖（`FinanceOverrides`）中显式配置 `tax_categories`、`credit_pools`、`surtaxes` 与 `income_tax`（当前官方财务评价器聚焦项目全投资税后评价，不包含债务融资、资本金评价与税务申报）。
- IRR 结果需结合其状态（正常 / 无解 / 多解 / 退化 / 超出定义域 / 数值失败）解读，不存在“最低 IRR”硬约束输入。官方财务评价器仅在非负区间（$\ge 0$）内求解 IRR；当现金流仅存在负收益率根（即总回收不足以覆盖初始投入）时，IRR 明确返回空值并标注“超出定义域（`out_of_domain`）”。
- 若启用了互斥或分段税务等需要有限上下界的模型关系却未提供或无法推导出所需界，任务提交或构模诊断会精确指出关系来源与缺失边界，按提示补充合法物理范围即可。

## 经济与财税口径（`1.8.0`）

- **设备内聚经济二分（`existing` vs `new`）**：所有设备具体费用统一声明在系统建模设备实例的 `economics` 中，按资产来源严格二分：
  - **已建与虚拟边界设备（`existing`）**：仅可配置单向非负端口的 `energy_tariffs`（支持 `constant`、`time_series`、`monthly_tiered` 三类定价，允许负现货电价按原合同方向月内线性冲减；分月典型日分时电价通过数据生成器 `ies.data_generator.monthly_tou` 展开为 `data_full` 价格序列后经 `time_series` 绑定）及可选功率端口的 `max_capacity_charge`（按公历自然月最大使用功率收费），禁止声明建设费或维护费。
  - **新建设备（`new`）**：仅可配置多科目 `construction[]`（每项含可选 `fixed` 与 `linear[]` 并独立绑定 `capital` 科目）与混合 `maintenance[]`（任意组合 `annual_constant` 年度固定、`annual_series` 指定运营年序列及 `interface_flow` 端口流量变动维护），禁止声明 `energy_tariffs`。*(燃气等体积流量使用 `m³`/`m³/h` 等页面支持单位。)*
- **地区通用 `FinanceProfile` 与 `FinanceOverrides`**：地区财税预设仅承载跨项目通用的 `tax_categories`（`operating` / `capital`）、`credit_pools`、`surtaxes`、`income_tax` 及通用 `net_cashflows`，禁止引用具体项目设备实例 ID；项目差异化税率调整或引用设备实例的全局收付公式（`amounts`、`cash_movements`、`assets`、`net_cashflows`）统一写在 `FinanceOverrides` 中。
- **可选建自动门控**：系统不设独立的费用发生条件字段；将新建设备关联到 `mode: optional` 的建设单元后，未选建（$z=0$）时其全部 `construction[]` 与 `maintenance[]` 自动归零，且其已连接外部端口流量须为零。
- **按月梯度计价（`monthly_tiered`）凸性与求解边界**：按公历自然月累计能量分档计价时，购入单调不减（或外售单调不增）的凸阶梯在单调压紧认证成立时采用零整数连续分段包络；**递减购入（后档单价更低）或递增外售属于非凸分段线性计价，会破坏线性松弛紧度并极大减慢通用 MILP 求解速度，需使用支持精确分段编码的专用求解器并谨慎控制长周期规模**。
- **账面折旧与期末残值自动回收（`salvage_recoveries`）**：所有资本化资产均独立于 `income_tax.enabled` 开关计算逐年直线折旧与年末账面净值（关闭所得税仅跳过折旧抵税，不改变账面净值）；凡所属 `capital` 科目设置 `salvage_recovery: true` 的资产，在评价期末（`t = E`）自动将剩余账面净值作为税后现金流入记入 `salvage_recoveries` 并汇入 `annual_net_flows[E]`（设为 `false` 时无自动期末回款，不得通过 `net_cashflows` 重复补记）。

## 当前 `2.0.0` 边界与限制

- `2.0.0` 公众正式版完成冻结公开契约基线（`1.0.0`）与国际多地区工程能力收敛：原生支持 5 种单一项目结算币种（`CNY`、`USD`、`EUR`、`JPY`、`GBP`）、内置多地区财税模板（中国增值税、美国 MACRS/销售税、欧盟增值税与零税率基准，新增 `list_finance_templates` / `apply_finance_template` 使 MCP 工具扩展至 61 个）、法定比例表/加速折旧（`finance.schedule_depreciation`）与无抵扣池销售税科目、单机一致性备份升级回滚工具（`pies-ops.sh` / `pies-ops.ps1`）及重启期官方基础套件增量收敛；
- `1.11.0` 在 `1.10.0` 基础上完成面向外部 Agent 的 MCP 信息架构、渐进式披露与自纠正升级：提供紧凑操作指南型 `initialize.instructions`、5 份只读导航资源 `pies://guide/{start,concepts,modeling,results,extensions}` 与 `pies://manual/{locale}/{doc_id}` 模板、默认摘要按需展开读取契约、`get_draft_command_schema` 单源草稿命令发现、前后端共用的仓内单源诊断目录（`contracts/diagnostics/messages-1.0.0.json`）、8 个严格校验的内置 Prompts、全量 59 工具 `annotations` 及 14 个核心工具精简 `outputSchema`；
- `1.10.0` 在 `1.9.0` 自包含设备原型（`ADR-0020`）基础上完成数据生成器与数据集 DAG 重构（`ADR-0021`）：将运营年限上移至项目创建期四字段基线（`resolution` / `start_year` / `operation_years` / `scenario_mode`），退役运行期 `predictor` / `predictions[]` / `data_predict` 与硬编码内置样例入口，以独立的 `data_generator` 插件家族（官方 6 款：`ies.data_generator.sample_load@1.0.0`、`ies.data_generator.tou_tariff@1.0.0`、`ies.data_generator.monthly_tou@1.0.0`、`ies.data_generator.naive@1.0.0`、`ies.data_generator.seasonal_joint@1.0.0`、`ies.data_generator.resample@1.0.0`）、数据集静态 DAG 依赖、异步整体拓扑重新生成与原子版本发布统一承载数据合成与外推；项目包与项目克隆支持两类传递上游闭包与身份重映射，导入项目包无需预装 `data_generator` 插件即可直接求解与浏览；
- 生态制品遵循 **Plan B 单活动版本策略**：不支持同 ID 多版本并行安装、切换或对历史任务按版本号钉死；`2.0.0` 正式发布前自有契约遵循单一当前契约原则（升级 `1.9.0` 时迁移 `v1_9_0_self_contained_prototypes` 清理遗留草稿及废弃项目模型/模板表，已封存的历史结果证据 `Evidence` 保持只读原貌、绝不重写）；
- 外部导入校验严格按三分边界处理（市场下载强验 `sha256`，带摘要离线包核验所给 `sha256`，裸离线包仅校验归档与契约），入库后内部不存储或重复计算 `sha256`；
- 专业结果评价（财务、可靠性、敏感性、碳排与多方案比选等）统一经开放 `evaluator` 插件或外部 MCP / API 扩展，平台核心不内置四维评估引擎；项目包导入暂不提供待处理提案管理列表；
- 管理员审计日志仅支持只读查询，运维巡检与备份恢复需在服务端操作；
- 官方帮助中心同步提供简体中文与英文版。

版本路线图详见 [Roadmap](../../changelog/roadmap.md)。
