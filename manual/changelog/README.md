# 更新日志

本页只记录已经实现并通过验收的变化，按完成时间倒序排列。每个版本条目固定回答四个问题：**什么时候完成、更新了什么、解决了什么问题、版本进展到哪里**。尚未实现的工作只写入 [Roadmap](roadmap.md)。

## 当前版本状态

| 口径 | 当前状态 |
| --- | --- |
| 仓库产品版本（`backend/pyproject.toml`） | `2.2.0`（`beta` 分支开发版，尚未冻结发版） |
| 最新正式发布版本 | `2.1.0`（2026-12-26 正式发布，含 GHCR/TCR/ACR/Docker Hub 四源双架构镜像、GitHub Release 与 `pIES-Market` 30 款官方制品双发上线） |
| 通用建模与计算升级 | 声明式设备/系统方程、分月电价、自然月需量、嵌入式税务、单向并联评价流水线、开放插件与模型生态、工程语义与量纲画像、MCP 开放协同工作流、全站视觉设计与交互升级、长周期 MILP 结构加速与稳定性回归、设备内聚经济建模与地区通用财税配置重构（`ADR-0019`）、自包含设备原型契约与 Copy-on-Drop 节点（`ADR-0020`）、数据生成器与数据集 DAG 整体拓扑重构（`ADR-0021`）、面向外部 Agent 的 MCP 信息架构与渐进式披露升级（`1.11.0`）、评价器自声明指标目录与计算配置实体/因子绑定（`1.12.0` / `ADR-0022`）、单机一致性运维、公开契约冻结与正式兼容迁移政策（`2.0.0` / `ADR-0023`），以及 `ADR-0024` 契约收口、多地区/5 币种、按月声明模式、公式数据生成器、`r4` 官方设备打磨、一键引导安装与离线项目包统一版本段迁移（`2.1.0`）均已交付 |
| 下一开发目标 | 见 [Roadmap](roadmap.md) |
| 最低可直升公开基线（`MIN_UPGRADE_FROM`） | `2.0.0`（支持整库原地升级与旧版离线项目包跨机导入自动迁移至当前版本） |
| 首个面向公众发布的版本 | `2.0.0` |

## 未发布（`beta`）

### 2026-12-30 — 园区规划演进 Phase 1：官方蓄能/热力/管道/CHP 升版 `r5`、工业与柔性负荷原型包及双口储能预检告警（`2.2.0`）

- **什么时候完成**：2026-12-30（`beta` 研发分支，尚未冻结发版）。
- **更新了什么**：
  - **蓄能原型统一升版 `r5` 与单侧连线预检预警（Slice 1.1）**：保持已发布 `r4` 目录不可变，新增 `ies.device.battery@r5`（`charge_in` + `discharge_out` 双单向口、单一双向 PCS `rated_power_kw` 与默认 `1.0` 的 `charge_power_ratio`、默认常值 `1.0` 的预定义容量保持率 `capacity_retention`，直接支持非负 `interface_flow` 度电循环磨损、`FinanceOverrides` `device_flow` 放电补贴与跨交直流母线连接）与 `ies.device.thermal_storage@r5`（独立 `heat_in` + `heat_out` 双单向口并解耦 `max_charge_kw` / `max_discharge_kw`，物理阻断逆温差/逆压级倒灌）；在 `precheck.py` 与单源诊断目录 `contracts/diagnostics/messages-1.0.0.json` 新增 `CONN-NODE-002`（`ies.diag.conn.storage_one_sided` / `ies.fix.conn.storage_one_sided`），对同时声明 `in` 与 `out` 端口但仅单侧连线的 `storage` 设备输出非阻断警告。
  - **工业热力、限容支路、抽背 CHP 与双工况冰蓄冷原型（Slice 1.2 A）**：新增 `ies.device.transport_pipe@r5`（带输送容量上限 `rated_capacity_kw` 的纯热力管道，不设强制电端口）、`ies.device.pumped_pipe@r1`（含循环泵电耗与 `pump_power_ratio` 的限容管道）、`ies.device.waste_heat_pump@r1`（同时满足 $Q_{\text{out}} = P_{\text{el}} \cdot \text{COP}$ 与 $Q_{\text{out}} = P_{\text{el}} + Q_{\text{source}}$ 的受限余热源热泵）、`ies.device.steam_prv@r1`（单向 `steam_high` → `steam_low` 蒸汽减温减压器）、`ies.device.chp@r5`（含抽背线性多边形电热可行域、热力学第一定律综合效率上限与逐时电功率爬坡约束）及 `ies.device.ice_storage_chiller@r1`（空调/制冰双工况共享压缩机容量、分工况 COP 与制冰/融冰互斥的冰蓄冷主机）。
  - **三款柔性/分级关键负荷原型（Slice 1.2 B）**：新增 `ies.device.ev_charging_load@r1`（凸累计到离场窗口有序充电负荷）、`ies.device.buffered_process_load@r1`（带缓冲带、最低连续出力比与散热/损耗率的连续工艺负荷）及 `ies.device.curtailable_critical_load@r1`（含一级不可削减底线 `min_served_ratio` 与显式 `unserved` 缺供变量的分级可削减关键负荷，与 `ies.evaluator.reliability@1.0.0` 直接衔接）。
  - **双语文档与市场目录同步**：更新 `market/README.md` 与中英文系统建模用户指南，补全 `r5` 及新增工业/柔性负荷原型的说明与双口储能预检提示。
- **解决了什么问题**：补齐园区级规划中最核心的电化学/热化学不对称蓄能与度电磨损、受限余热回收、多压蒸汽不可逆减压、支线输配限流与泵耗、抽背 CHP 爬坡与可行域、双工况蓄冰以及有序充电/连续缓冲工艺/N-1 缺供量化模型库，全程零底层契约改动、零数据库迁移，存量 `r4` 项目依托 Copy-on-Drop 无损兼容。
- **版本进展到哪里**：位于 `beta` 开发分支待后续发版冻结（`schema_version` 保持 `"1.0.0"`，零数据库结构迁移）。

### 2026-12-30 — 园区规划演进 Phase 0：碳排/保供/敏感性评价器拆分与发布、开放自定义载体及 `kgce`/`tce` 能量单位（`2.2.0`）

- **什么时候完成**：2026-12-30（`beta` 研发分支，尚未冻结发版）。
- **更新了什么**：
  - **评价器单一职责拆分与下架门禁对齐**：将旧混合评价器 `ies.evaluator.carbon_reliability@1.3.0` 标记 `delisted: true` 下架（同步在 `market/pies_market/export_official.py` 对齐与 `check_pr` 一致的 `delist-only` 单字段变更放行规则），拆分为独立发布的两款官方评价器：
    - `ies.evaluator.carbon@1.0.0`：默认自动归集已建外购端口（`asset_origin: existing` + `direction: purchase`）Scope 1+2 排放，内置 2023 年中国电力及国标/IPCC 天然气与外购热力年份标注预设，遇未知外购载体显式报错防静默计零，支持 `emission_bindings` 覆盖、`excluded_ports` 剔除、`allow_export_offset` 外送抵扣、动态 CSV 因子、分年排放明细表，并严格按园区净用电边界（含热泵等电转热设备与储能损耗）拆分输出三项绿电比例指标；可再生自动识别仅匹配官方光伏/风电原型或 Copy-on-Drop 透传至 `extensions["ies.prototype_tags"]` 的 `renewable` 标签（不再泛化视所有 `generation` 设备为可再生）；明确披露逐时同步绿电核算边界，检测到非同步时段外送电时自动在摘要、披露表及 `extensions["ies.green_accounting"]` 中警示；
    - `ies.evaluator.reliability@1.0.0`：读取正常调度解在每个潜在停电步起点的真实前置储能量（`k=0` 取 `initial_soc * capacity_kwh`，`k>=1` 取步末值 `stored_energy[k-1]`），支持独立 `emergency_min_soc` 应急放电下限覆盖、多储能水桶分配、逐时停电窗口离散积分（输出最差连续保障时长、最不利窗口缺供电量 EUE、达标窗口占比与常规未供电量），无关键负荷时如实返回 `null` 而非伪造 `100%`；并按设备粒度强校验所有已建关键负荷均命中 `load_variable_ids` 已供功率序列（`unserved_variable_ids` 仅参与总需求累加，不能单独替代负荷匹配）、所有已建正容量备用储能均解析出明确放电功率属性（缺失即快速失败，不静默漏计也不回退为无穷大功率）。
  - **免重求解财务敏感性评价器**：新增 `ies.evaluator.financial_sensitivity@1.0.0`（通过 `official_inject.yaml` 复用 `market/official_shared/ies_official_compute/` 增量前向财税计算核，保持已发布 `ies.evaluator.finance@1.3.2` 不可变），明确标注“固定装机、原调度下的财务敏感性”，全量重算增值税抵扣池、附加税、折旧税盾、期末残值与企业所得税，输出与主财评 `0% / 0 pp` 基准严格一致的单因素龙卷风排序与“能源价格 × 建设造价” $5 \times 5$ 二维税后 NPV/IRR 矩阵。
  - **开放自定义能源载体与 `kgce`/`tce` 能量单位**：解除装配（`assembly`）与项目预检（`precheck`）中硬编码的可连接 `carrier` 白名单，改为按 `type in ("in", "out", "bidirectional")` 与端口物理量纲通用识别（原生放行 `steam_high`、`steam_low`、`waste_heat`、`hydrogen`、`electricity_dc` 等合法 `snake_case` 载体，严格排除 `predefined`/`blind` 端口进入母线源汇平衡，保留 `gas` 外生单向汇豁免）；前端画布新增浅/深双主题高对比度自定义载体确定性配色（`--ies-carrier-custom-0..7`）与可读名称回退；公共单位词表按 GB/T 2589—2020 在**能量**类别（`CATEGORY_ENERGY`）下新增 `kgce`（`29,307,600 J`）与 `tce`（`29,307,600,000 J`），杜绝与 `tCO2` 等质量单位混算并支持标准煤折算量纲代数闭合。
  - **`r4` 默认假设勘误与双语手册同步**：在使用者指南补充 `battery@r4`（规模属性默认 `null` 与 `CN-Mainland` 参考造价）、`heat_pump@r4`（假设充足环境热源）与 `transport_pipe@r4`（默认无流量上限与泵耗）说明，同步更新计算配置指南、开发者指南（单位表、设备模型载体与装配网络规则）及 `market/README.md`。
- **解决了什么问题**：消除旧混合评价器“伪 100% 可靠率”与绿电分母混淆带来的工程误判，补齐免重求解全税制二维敏感性与真实停电保供校核能力，打通化工多压蒸汽、余热回收、绿氢与直流微网等园区自定义载体建模链路与综合能耗标准煤量纲支撑。
- **版本进展到哪里**：位于 `beta` 开发分支待后续发版冻结（`schema_version` 保持 `"1.0.0"`，零数据库结构迁移）。

### 2026-12-29 — 计算生态角色重定、生成器/求解器数学能力解耦与前端能力感知选型（`2.2.0` / `ADR-0025`）

- **什么时候完成**：2026-12-29（`beta` 研发分支，尚未冻结发版）。
- **更新了什么**：
  - **角色重定与三层数学能力匹配**：在既有 14 份 `1.0.0` 公开契约基线上向后兼容新增可选 `math_model` 字段（`plugin` / `solver-bundle` / `market-index`，零新增契约文件），确立 `generator`（数学建模）与 `solver`（数学求解）通过标准数学模型与数学能力声明实现多对多解耦；落地 Layer 1 格式契约、Layer 2 静态数学能力（含 `lp ⊆ milp` 等连续退化包容与条件能力提示）及 Layer 3 生成出口与求解启动前动态实例核验。
  - **求解器无关官方生成器与 MPS 自主结构识别求解器**：产品版本元数据升至 `2.2.0`；新增求解器无关官方生成器 `ies.generator.milp@1.0.0`（输出纯标准 SI `problem.mps`、`variable_map` 与实例 `math_model`，零求解器私有参数与侧车提示文件）；新增 `ies.solver.highs@1.16.3`（直接从 `problem.mps` $O(\text{nnz})$ 自主识别互补互斥结构与整数列，内聚 2 的幂次 Ruiz 平衡与动态求解策略，提供 `options.solver.strategy: "auto" | "off"`）与不含 `sos1` 的极简参照求解器 `ies.solver.highspy_ref@1.2.0`；下架旧版 `ies.generator.highs_milp/*`、`ies.solver.highs/1.16.2` 与 `ies.solver.highspy_ref/1.1.0`，并将官方套件默认生成器切换至 `ies.generator.milp`（`bootstrap_suite.py` 自动继承管理员禁用态、非内置替换与成员启用偏好）。
  - **可编辑配置平滑迁移**：在 `next_release.py` 登记按 `project_id` 隔离的纯 SQL/JSON 迁移步骤（同时覆盖整库升级与离线 `.pies.zip` 导入），仅追加新 `calc_configs` 修订将可编辑旧配置迁移至 `ies.generator.milp@1.0.0`，并在求解器可对齐 `ies.solver.highs@1.16.3` 时原子迁入 `options.solver.strategy: "off"`，不改写历史修订与不可变快照。
  - **前端能力感知选型与文档同步**：计算配置页（`ConfigPage`）、扩展中心卡片（`CustomizationPage`）与制品详情页（`ArtifactDetailPage`）新增 `math_model` 数学能力徽标与即时配对兼容性提示（含 `sos1` 等条件能力非阻断提醒），同步更新平台工程语义、双语开发者/使用者指南及 `pies-mcp-workflow` Skill。
- **解决了什么问题**：消除 `ies.generator.highs_milp` 与 `acceleration.json` 带来的生成器/求解器私有绑定与求解器无关性漂移，使研究者可自由固定模型对比求解器或固定求解器对比建模方法，并在选型与求解前精准拦截能力不匹配。
- **版本进展到哪里**：位于 `beta` 开发分支待后续发版冻结（`next_release.py` 滚动迁移段尚未冻结）。

### 2026-12-26 — 地区财税规则修正、官方计算插件升版与中英文诊断一致性收口

- **什么时候完成**：2026-12-26（`beta` 研发分支，尚未冻结发版）。
- **更新了什么**：
  - **地区财税规则与插件版本**：修正中国大陆模板冷量载体 `cooling` → `cool`（保留水载体中性），新增中国留抵退税次期抵减附加税计税依据（`deduct_credit_refunds`，按池共享）与美国 2017 后一般公司 NOL 80% 限额及无限期结转（`loss_deduction_limit_ratio`、`loss_carryforward_indefinite`、可空 `last_usable_year`）；保持已发布 `ies.generator.highs_milp@1.4.1` 与 `ies.evaluator.finance@1.3.1` 不变，新增 `1.4.2` 与 `1.3.2` 官方补丁版本；内置地区模板引入 `template_version` 确定性版本化 ID 机制（v1 为 `tpl.<slug>.<currency>`，语义变更的 CN/US 升至 `template_version=2`，生成 `tpl.<slug>.v2.<currency>`），保持已登记旧模板不可变与离线项目包往返无损，`next_release.STEPS` 保持为空。
  - **诊断与中英文一致性**：补齐财务三件套结构化错误键（`ies.finance.error.*`，主消息无 `{detail}`），拆分原始技术详情至 `raw_detail`；同步双语开发者/用户手册并纠正关于日本/英国内置模板的误述。
- **解决了什么问题**：修复官方冷量端口税目错配、中国留抵退税后附加税基未抵减、美国一般公司新生亏损抵扣规则偏差及跨语言错误透出问题。
- **版本进展到哪里**：位于 `beta` 开发分支待最终验收与后续版本段冻结。

## `2.1.0` — 公开版本段迁移冻结、多地区/5 币种、按月声明与公式生成器、`r4` 设备打磨与离线包统一迁移

### 2026-12-26 — `2.1.0` 发版冻结：冻结 `v2_1_0` 迁移段、全仓版本对齐与移除 README 施工提示

- **什么时候完成**：2026-12-26，完成 `v2.1.0` 正式发版前冻结与全仓版本号对齐。
- **更新了什么**：
  - **冻结公开版本段 `v2_1_0`**：将 `next_release.py` 中累积的 11 步幂等迁移冻结为不可变模块 [v2_1_0.py](../../backend/iesplan/migrations/releases/v2_1_0.py) 并登记至 [registry.py](../../backend/iesplan/migrations/registry.py) 的 `FROZEN_RELEASE_MIGRATIONS`（保持 `MIN_UPGRADE_FROM = "2.0.0"`），将 `next_release.STEPS` 重置为空元组并通过 `python -m iesplan.migrations --verify-release-ready` 门禁校验。
  - **全仓版本对齐至 `2.1.0`**：统一更新 `backend/pyproject.toml`、`frontend/package.json`、`market/pyproject.toml`、`job_runner/pyproject.toml`、`market_gateway/pyproject.toml`、`CITATION.cff` 及 `scripts/install.{sh,ps1}` 默认稳定标签为 `2.1.0` / `v2.1.0`。
  - **更新中英文 README**：移除“安装方式升级施工中”提示，同步版本号徽章至 `v2.1.0`。
- **解决了什么问题**：满足 `release-images.yml` 发版门禁与 `AGENTS.md` §7 迁移冻结规范，使 `v2.0.0` 生产库与离线项目包均可按公开版本段链平滑升级至 `v2.1.0`。
- **版本进展到哪里**：仓库产品版本为 `2.1.0`，待合入 `master` 并推送 `v2.1.0` Tag 触发多架构镜像构建与发布。

### 2026-12-25 — 离线项目包导入接入统一公开版本段迁移链

- **什么时候完成**：2026-12-25，打通旧版 `.pies.zip` 离线项目包导入与平台公开版本段向前迁移机制，零重复维护第二套兼容代码。
- **更新了什么**：
  - **版本护栏与迁移编排（[runner.py](../../backend/iesplan/migrations/runner.py)、[guards.py](../../backend/iesplan/migrations/guards.py)）**：新增 `PackageMigrationError`、`plan_package_import_migrations` 与 `run_package_import_migrations`，对项目包 `manifest.exporter_version` 执行与整库升级对称的版本护栏（低于 `MIN_UPGRADE_FROM` 或高于当前版本在导入提案阶段明确拒收）。
  - **导入提案与同事务迁移（[transfers.py](../../backend/iesplan/application/packages/transfers.py)）**：`import_proposal` 对需迁移旧版包保留全部安全、结构与含 `price_object_id` 的数据集闭包校验，并在 `review_summary.migration` 披露待执行版本段；`confirm_import` 先落库恢复包内原始状态（兼容目标库已回填同名 `FinanceProfile` 复用），随即在同一数据库事务内直接复用既有公开版本段迁移函数、同步有效财务快照并按当前最新契约严格校验（失败整体回滚），随后照常执行 `upgrade_project_plugin_instances`。
  - **双语兼容政策同步**：更新中英文 [compatibility-and-migration.md](../developer-guide/zh-CN/compatibility-and-migration.md)，明确整库升级与项目包导入共用同一套公开版本段向前链式迁移机制。
- **解决了什么问题**：由于设备节点采用 Copy-on-Drop 固化在草稿中、仅靠插件实例升级无法覆盖平台数据契约演进，接入统一版本段迁移后，旧公开版（如 `v2.0.0`）导出的 `.pies.zip` 项目包（含 `monthly_daily`、`data_repeat`、`ies.price-series` / `pricing.ref`、旧规划约束标签与待回填财税预设）可直接跨机导入新版 pIES 并自动完成无损升级。
- **版本进展到哪里**：仓库产品版本为 `2.0.0`，已通过 Docker 迁移与项目包导入回归验证。

### 2026-12-25 — 安装脚本新增 Docker / Compose v2 一键环境安装引导

- **什么时候完成**：2026-12-25，降低非技术用户首次安装前置门槛（不影响已安装环境用户）。
- **更新了什么**：
  - [install.sh](../../scripts/install.sh)（Linux / macOS）：未检测到 `docker` 时，按系统给出官方/社区一键安装命令（Linux 国内推荐 `linuxmirrors.cn/docker.sh`、官方 `get.docker.com` 阿里云/国际源；macOS 支持 `brew install --cask docker` 或官网 `.dmg`），交互式终端可确认后直接代为调用并引导启动服务/加入 `docker` 组；`docker info` 与 `docker compose version` 失败时亦区分 macOS 与 Linux 给出对应操作指引。
  - [install.ps1](../../scripts/install.ps1)（Windows）：未检测到 `docker` 时给出 `winget install -e --id Docker.DockerDesktop` 与官方安装包指引（含 WSL 2 / 虚拟化与重启提示），交互式终端可确认后自动执行 `winget` 安装；检测到已安装但未启动时可交互引导拉起 Docker Desktop。
  - 已安装并启动 Docker + Compose v2 的用户无任何额外交互，直接进入 pIES 安装流程。
- **解决了什么问题**：减少非技术用户首次安装时因缺失 Docker / Compose v2 或服务未启动而卡在英文报错与手动查命令的门槛。
- **版本进展到哪里**：仓库产品版本为 `2.0.0`，已通过 `test_installers.py` 回归及脚本语法/编码校验。

### 2026-12-25 — 修复纯中文项目名与连线名在装配导出时的 ID 冲突与名称覆盖

- **什么时候完成**：2026-12-25，修复装配导出器对纯中文/非 ASCII 名称的处理缺陷（无需数据库迁移）。
- **更新了什么**：
  - **纯中文连线 ID 按唯一化端点派生**：[builder.py](../../backend/iesplan/assembly/builder.py) 保留连接名非空/非空白校验（仍报 `ASM-CONV-001: connection_id_missing`）；当连接名含非 ASCII 字符或 slug 为空时，改用已唯一化的端点（`{from_ref_base}_{from_port}_to_{to_ref_base}_{to_port}`）生成确定性合法 `edge_id`；纯 ASCII 连接名保持原行为；同端点重复连线仍报 `ASM-CONV-001: duplicate_connection`。
  - **纯中文项目名回退与保留 `assembly.name`**：当项目名无法 slug 化时回退为 `assembly.id = "assembly"`，不再报 `assembly_id_empty` 阻断；同时修复设备遍历循环局部变量 `name` 覆盖外层项目名的缺陷（改名为 `dev_name`），确保导出的 `assembly.name` 完整保留原项目名。
  - **同步双语使用者指南与回归测试**：更新 [system-modeling.md](../user-guide/zh-CN/system-modeling.md) 与英文版说明，并在 `test_assembly_artifact.py` 补齐纯中文项目名、同端口多条纯中文连线、重复纯中文连线与空白连线名回归用例。
- **解决了什么问题**：避免多台纯中文命名设备连向相同端口（如 `燃气锅炉.heat_out->热负荷.heat_in` 与 `热泵.heat_out->热负荷.heat_in`）时因剥离中文字符冲突误报 `ASM-CONV-001: duplicate_connection`，以及纯中文项目名导出阻断或 `assembly.name` 被最后一个设备名覆盖的问题。
- **版本进展到哪里**：仓库产品版本为 `2.0.0`，已完成 Docker 后端受影响测试（84 passed）与 Ruff 检查。

### 2026-12-25 — 新增预定义接口按月声明模式（`monthly`）与设备参数可选角色（`role`）

- **什么时候完成**：2026-12-25，完成通用声明式建模与经济参数筛选增强（完全向前兼容，无需数据库迁移）。
- **更新了什么**：
  - **预定义接口按月声明模式（`mode: "monthly"`）**：设备原型 Schema、装配 Schema、后端解析/预检（含 `property_ref` 上下界解析及 `null` 属性安全跳过）、市场校验及 `sequences.py` 公历展开（与 `compute_vat_month_spans` 对齐，支持闰年 2 月 29 日与 `15min`/`30min`/`1h`）全面支持 `{mode: "monthly", values: [12 个有限数]}`，数值按接口声明单位解释，求解器零改动。
  - **设备参数可选角色（`properties.<pid>.role`）**：支持 `"sizing" | "technical" | "constant"`（缺省省略）；前端 `DeviceEconomicsEditor` 与 `DevicePackageWorkbench` 在任意参数声明 `role` 时仅将 `role: sizing` 的数值参数作为“按规模乘算”默认候选（未声明时回退全部数值参数，剔除非数值 string/boolean 并保留已有绑定）。
  - **双语编辑器与文档同步**：`ModelPage` 与 `DevicePackageWorkbench` 支持 `constant`/`monthly` 切换及 12 月网格负数/小数输入（本地草稿 + 失焦提交），同步更新双语开发者指南与使用者指南。
- **解决了什么问题**：免去用户为分月变化的效率/COP/气温等参数手工创建 CSV 或数据生成器，并避免建设/维护费“按规模乘算”下拉列表混入技术参数或非数值参数。
- **版本进展到哪里**：仓库产品版本为 `2.0.0`，已通过后端/市场/前端逻辑单测及隔离 Docker Chromium Playwright 回归（覆盖模式切换、负数/小数输入、保存重载、角色筛选与旧绑定保留）。

### 2026-12-25 — 文案统一为「生成数据序列」并在系统建模侧栏新增数据序列 `+` 快速入口

- **什么时候完成**：2026-12-25，完成数据准备与系统建模联动的易用性优化。
- **更新了什么**：
  - **统一按钮与弹窗文案**：将数据管理页及生成器弹窗的「插入数据生成器」/ `Insert Data Generator` 统一调整为「生成数据序列」/ `Generate data series`，并同步双语使用指南。
  - **系统建模侧栏 `+` 快速入口**：抽取共享上传组件 `DatasetUploadDialog`，在**系统建模**设备侧栏预定义接口数据序列与端口分时电价序列下拉框右侧新增 `+` 按钮；点击弹出「上传完整周期数据 / 生成数据序列」二选一窗口，上传或保存生成器后自动触发生成并在完成后刷新下拉列表，加载或轮询失败时展示明确错误提示、重试按钮与数据管理页跳转入口。
- **解决了什么问题**：避免在系统建模绑定数据序列时反复切换至数据管理页上传或生成序列，并消除「插入数据生成器」表述与实际目标不直观的问题。
- **版本进展到哪里**：仓库产品版本为 `2.0.0`，已完成前端构建、逻辑单测及隔离 Docker Playwright 快速入口回归验收。

### 2026-12-24 — 按公开版本段重构数据库迁移机制并确立 `v2.0.0` 为唯一公开基线

- **什么时候完成**：2026-12-24，完成公开版发版后的版本段链式迁移机制与基线收口。
- **更新了什么**：
  - **确立 `v2.0.0` 公开基线并退役未公开 `1.x` 迁移脚本**：移除 9 个未公开发布的 `1.x` 过渡迁移脚本，将其历史版本号保留在 `RETIRED_MIGRATION_VERSIONS` 并通过 `v2.0.0` 末条哨兵记录自动承接真实 `v2.0.0` 生产库升级；全新空库冷建表后直接登记当前基线水位，不再空跑历史数据转换。
  - **引入与下一版本号解耦的滚动累加段与版本段运行器**：新增 `iesplan.migrations.{guards,registry,releases/next_release}`，开发期契约/表结构变更统一以纯 SQL + JSON（零业务 ORM 耦合）累加至 `releases/next_release.py`（当前已纳入 `projects/project_versions.region` 与多币种约束扩展，以及活动草稿已退役 `monthly_daily` 计价的显式转换与提示，绝不触碰不可变历史快照/证据），发版前经汇总确认冻结为 `releases/vX_Y_Z.py` 并重置滚动段；CLI 新增 `--precheck`、`--status`、`--print-min-upgrade-from` 与 `--verify-release-ready`。
  - **同步双语兼容与部署手册**：更新 [compatibility-and-migration.md](../developer-guide/zh-CN/compatibility-and-migration.md) 与 [deployment.md](../developer-guide/zh-CN/deployment.md)。
- **解决了什么问题**：消除开发期反复猜测下一版本号、多跳升级导入演进 ORM 引发列漂移、以及空库空跑历史脚本等维护风险，并收口 `MIN_UPGRADE_FROM` 单一事实源供护栏与 CLI 构建检查统一读取。
- **版本进展到哪里**：仓库产品版本为 `2.0.0`，新迁移机制已完成单跳/跨多跳升级、护栏与 `v2.0.0` 老库快照等价性自动化验证。

### 2026-12-24 — 退役设备端 `monthly_daily` 计价并引入官方分月典型日价格生成器 `ies.data_generator.monthly_tou@1.0.0`

- **什么时候完成**：2026-12-24，完成设备端口能源计价收敛与全周期价格序列生成职责归口。
- **更新了什么**：
  - **新增官方数据生成器 `ies.data_generator.monthly_tou@1.0.0`**：接入「数据管理」数据集 DAG 与官方内置套件，消费 1～12 月单日 `ies.price-series` 分时价格曲线并按项目公历基线（含闰年 2 月 29 日、同币种兼容能量分母单位换算、可选年涨幅）确定性产出全运营期 `data_full` 标准价格 CSV，保持 `.device.zip` 与数据生成器零耦合、`.pies.zip` 继续完整随包携带物化 CSV 与配方溯源。
  - **全栈退役设备端 `monthly_daily` 计价**：从设备模型 Schema、装配 Schema、平台语义字典、后端解析/校验/物化/克隆/打包/提交门禁、市场校验器、官方求解包生成器（`ies.generator.highs_milp@1.4.0`）、官方财务评价器（`ies.evaluator.finance@1.3.0`）、前端表单编辑器以及双语手册与 MCP Skill 中彻底移除 `monthly_daily` 与 `finance.monthly_daily_prices`，端口 `pricing.kind` 收敛为 `constant` / `time_series` / `monthly_tiered` 三类（归档历史插件版本 `1.3.1` / `1.2.0` 保持不可变）。
- **解决了什么问题**：消除设备侧栏中“分月典型日”12 月繁琐下拉与后端隐式展开职责重叠，将全部全周期价格序列展开统一归口至「数据管理」数据生成器 DAG。
- **版本进展到哪里**：仓库产品版本为 `2.0.0`，新插件与全栈清理已完成契约、构建与自动化测试验证。

### 2026-12-24 — 建模侧栏经济表单易用性优化与地区旗帜展示范围收敛

- **什么时候完成**：2026-12-24，在 `2.0.0` 多地区报价预设重构后完成人工体验反馈收口。
- **更新了什么**：
  - **已配合法财税科目默认折叠**：[DeviceEconomicsEditor.tsx](../../frontend/src/features/modeling/components/DeviceEconomicsEditor.tsx) 对所有已绑定合法财税科目的能源计价、建设费与维护费条目默认折叠为一行摘要（含无 `default_tax_categories` 的既有项目与示范包），点击「更改 / 收起」按需调整，仅在科目缺失或失效时自动展开。
  - **计价方式与规模计费基准说明**：将能源计价方式选项改为工程可读名称并在下拉下方展示当前模式说明；建设费（固定造价、按规模乘算）与维护费（`annual_constant` / `annual_series`）参数下拉改为展示设备参数工程名称与单位（`propertyOptions`），并补充清晰计费公式与基准提示。
  - **地区旗帜 Emoji 展示范围收敛**：仅在「模型与算法」市场选型卡片与画布右侧只读参考报价卡片展示地区旗帜徽标，移除系统建模左侧候选选框与设备库抽屉中的地区 Emoji，保持画布选框简洁；同步更新双语开发者指南与使用者指南。
- **解决了什么问题**：消除旧项目公共电网端口直接摊开无关财税下拉选项的干扰，明确“分月分时典型日”与光伏设备规模参数乘算计费的工程含义，并保持系统建模选框清爽。
- **版本进展到哪里**：仓库产品版本为 `2.0.0`，本次交互优化已通过前端构建、逻辑单测与 Chromium Playwright 回归验证。

## `2.0.0` — 公开契约冻结、正式兼容迁移政策、单机一致性运维与全仓版本对齐（`ADR-0023`）

### 2026-12-19 — `2.0.0` 发布准备收口：生态双发上线、示范包复验与国内加速构建修复

- **什么时候完成**：2026-12-19，完成 `2.0.0` 多仓生态联动（阶段 3）与发版前示范包/安装脚本收口。
- **更新了什么**：
  - **公共市场与投稿网关 `2.0.0` 上线**：回迁 `pIES-Market` 顶栏官网/GitHub 导航（PR #165）；将独立市场仓库 `ThermalEng/pIES-Market` 切换至 `2.0.0` 契约并双发 28 款官方制品至 GitHub Pages 与 `https://market.pies.maopao.fun/`；重建并切流 Cloud Run `pies-market-gateway` 至 `2.0.0`，在 EdgeOne 为 `/v1/otp/request` 启用按 IP 精准限流并完成 `126.com` 真实邮箱投稿闭环验收。
  - **示范项目包重导与安装基建收口**：重新导出 `campus-pv-gas.zip` 与 `campus-heat-pump.zip`（补齐设备 `category` 字段与 `pies 2.0.0` 导出元数据，开箱支持 `v1.12.0` 评价器 `project_reference` 类别过滤）；修复 `backend/Dockerfile` 在设置 `DEBIAN_MIRROR`（`PIES_MIRROR=cn`）且 Debian 13 无 `/etc/apt/sources.list` 时循环返回非零退出码的问题；将一键安装脚本 `scripts/install.sh` 与 `scripts/install.ps1` 默认引用预定为正式标签 `v2.0.0`（保留 `--branch` / `--tag` 覆盖）并补充 `pies-ops` 提示；同步更新双语 `README` 与更新日志。
- **解决了什么问题**：补齐 `2.0.0` 打标签发布前的生态联动、示范包开箱兼容性与国内加速构建稳定性闭环。
- **版本进展到哪里**：仓库产品版本为 `2.0.0`，主仓与生态侧均已就绪，待本 PR 合入后打正式 `v2.0.0` Tag、同步 Gitee、发布 GitHub Release 并完成无参数冷安装复验。

### 2026-12-19 — `2.0.0` 阶段 2：ADR-0023 契约冻结与正式兼容迁移政策、`<3.0.0` 兼容上限解锁与全仓 5 子包统一至 `2.0.0`

- **什么时候完成**：2026-12-19，紧接阶段 1（PR #163）完成 `2.0.0` 契约冻结、兼容政策定稿与全仓版本对齐。
- **更新了什么**：
  - **ADR-0023 与架构宪法 `1.30.0`**：修订架构宪法 §2.2 / §5.3 / §7.8 / §18，新增双语权威正文 [公开契约兼容与数据迁移政策](../developer-guide/zh-CN/compatibility-and-migration.md) 并注册至内置帮助中心与 MCP 文档白名单；正式冻结 `contracts/schemas/` 全部 14 份 `1.0.0` 契约资产（13 份公共 JSON Schema + 1 份平台工程语义数据文件）及 CSV/项目包/运维归档为首个公众稳定基线，明确产品 SemVer、数据库向前迁移与退役窗口、`CalcSnapshot` / `Evidence` 不可变追溯边界及第三方制品兼容规则。
  - **28 款官方/参考制品原地解锁至 `<3.0.0`**：保留全部既有制品版本/修订号与真实下界，将 16 款设备原型（`r3`）、5 款数据生成器与 7 款核心/参考插件的 `compatibility.pies` 上限由 `<2.0.0` 放宽至 `<3.0.0`；同步更新前端设备原型打包默认模板与开发者文档示例为 `>=2.0.0,<3.0.0`。
  - **全仓 5 子包统一至 `2.0.0` 并消除硬编码**：对齐 `backend`、`job_runner`、`market_gateway`、`frontend` 与 `market`（含 `CURRENT_PIES_VERSION = "2.0.0"`）至 `2.0.0`；`job_runner` 与 `market_gateway` 改为通过 `importlib.metadata.version(...)` 单源读取包版本，`market_gateway` 默认兼容区间改为按当前主版本自动推导 `<(MAJOR+1).0.0`。
- **解决了什么问题**：确立面向公众的正式契约冻结与数据迁移承诺，解除 `<2.0.0` 兼容上限对主程序升版的阻塞，并根除多子包版本漂移与硬编码隐患。
- **版本进展到哪里**：主仓 5 个子包已统一至 `2.0.0`；下一步进入阶段 3（`pIES-Market` 与投稿网关 `2.0.0` 生态联动）与阶段 4（冷安装、`demo/`、官网与 `v2.0.0` 正式 Tag 发布）。

## `1.12.0` — 评价器自声明指标目录、插件内建参考因子预设与计算配置实体/因子绑定（`ADR-0022` / `S1–S4`）

### 2026-12-19 — `2.0.0` 发布准备阶段 1：单机一键一致性备份/恢复/升级/回滚工具、向前迁移护栏与官方套件启动期增量收敛（PR #163）

- **什么时候完成**：2026-12-19，在 `1.12.0` 基线上完成 `2.0.0` 发布准备阶段 1 的核心工程收口。
- **更新了什么**：
  - **单机一致性运维工具（`scripts/pies-ops.sh` / `scripts/pies-ops.ps1`）**：新增 Linux/macOS（兼容 macOS 默认 Bash 3.2）与 Windows（PowerShell 5.1/7+，UTF-8 BOM + CRLF）零宿主机依赖四合一运维脚本，支持 `backup`、`verify`、`restore`、`upgrade`、`rollback` 及跨平台互通的 `ies.ops-backup@1.0.0` 归档格式（PostgreSQL 单事务清库+还原、`/data/objects` 容器内打包与原子替换、宿主机 `.env` / `--deploy-config` 配置保留、升级切换期间全程停写以及应用+已就绪插件镜像 `pies-rollback-*` 保留回切）。
  - **数据库向前升级护栏与依赖清理**：从 `backend/pyproject.toml` 移除未使用的 `alembic` 依赖；在 `iesplan.migrations` 公开门面新增 `FutureMigrationError`（防旧代码误连高版本库）、`UnsupportedUpgradePathError`（退役基线护栏）、`RETIRED_MIGRATION_VERSIONS` / `REQUIRED_PREREQUISITE_VERSIONS` 及 `migration_status()`。
  - **官方套件增量收敛与管理健康观测**：在 `official-suite/manifest.json` 注入声明的 `compatibility.pies` 元数据（零内部摘要）；升级 `bootstrap_official_suite()` 按版本/修订与兼容声明增量安装新增官方项或刷新变动的活跃 `offline_import` 制品（绝不复活管理员已禁用的制品，并逐用户保留既有启用状态）；在 `GET /api/admin/health` 暴露 `migrations` 与 `official_suite`（含 `disabled_official_ids` 与 `incompatible_artifacts`）。
- **解决了什么问题**：补齐 `2.0.0` 发布前单机部署一致性备份、恢复与秒级回滚工具链，消除旧代码误连新库或既有实例升级后官方内置套件滞后、回滚后插件镜像缺失等运维隐患。
- **版本进展到哪里**：仓库产品版本维持 `1.12.0`；`2.0.0` 阶段 1 基础设施就绪，下一步进入阶段 2（公开契约冻结、兼容迁移政策与 `<2.0.0` 兼容上限解锁）。

### 2026-12-18 — 通用 Schema 驱动评价器指标/预设/绑定全栈交付、双语自描述报告与 `0.x` 遗留清理（`S1–S4`）

- **什么时候完成**：2026-12-18，按 `ADR-0022` 分四个切片（`S1` 宪法 `1.29.0` 与单源契约 PR #158 → `S2` 后端 `parameter_bindings` 校验、删除保护、克隆/项目包闭包与阶段输入物化 PR #159 → `S3` 官方碳评价器 `1.1.0`、`pIES-Market` 索引/站点/网关、MCP 与通用性审计 PR #160 → `S4` 前端纯 Schema 驱动配置工作台、扩展中心指标/预设展示、双语结果与 `0.x` 死卡片清理及双语文档与升版 `1.12.0`）完成交付。
- **更新了什么**：
  - **单源契约与单位扩展（`S1`）**：修订《架构宪法》至 `1.29.0`；在单源公共单位词表增补 `kgCO2`（`to_si = 1.0`）并完善无量纲 `% ↔ 1/-` 兼容性；扩展 `plugin-1.0.0.schema.json` 支持 `indicators`（仅 `evaluator`）、`factor_presets` / `parameter_presets`（`evaluator` / `algorithm`，Copy-on-Pick）、`unit`、`project_reference`、`factor_reference` 与 `data_reference`（`evaluator` / `algorithm` 严禁 `data_raw`）；升级 `evaluation-report-1.0.0.schema.json` 支持纯字符串与 `{"zh-CN", "en-US"}` 本地化对象，并在 `market-index-1.0.0.schema.json` 新增评价器可选 `indicators` 摘要投影。
  - **后端通用绑定引擎与闭环（`S2`）**：新增零 ORM 依赖的 `iesplan.computation.parameter_bindings`（支持跨领域设备/端口约束过滤、乘积量纲代数校验、带 `.` / `\` 键名转义的 `param_path` 隔离、`unit_conversions` 合并注入 `parameters` / Schema 约束 / `indicators[].unit`）；打通 `CalculationConfig` 保存/预检/提交闸门、数据集引用删除保护（`409 DATA-DAG-002`）、项目克隆与离线包闭包及 `dataset_id` 1:1 重映射、`/work/in/series/parameters/<slot>.csv` 与 `series_manifest.parameters` 物化以及双语评价报告校验与本地化 Excel 导出。
  - **官方碳评价器 `1.1.0`、市场与 MCP（`S3`）**：将 `ies.evaluator.carbon_reliability@1.1.0` 与 `ies.evaluator.sample_carbon@1.1.0` 升级至 `1.12.0` 契约（声明指标与参考因子预设、支持常数与动态列因子绑定、直读 `time_axis.step_hours`、输出双语报告、缺失绑定端口时快速失败）；同步升级 `pIES-Market` 校验器/索引/静态站点/投稿网关、`/api/mcp` 目录与详情响应及官方 `pies-mcp-workflow` Skill。
  - **前端纯 Schema 驱动工作台与 `0.x` 清理（`S4`）**：在「计算配置」页交付零插件/字段名硬编码的 Schema 驱动参数工作台（运行前只读指标预览、`parameter_presets` 与按端口载能/乘积量纲筛选的 `factor_presets` Copy-on-Pick、画布设备/端口与常数/动态列因子绑定增删表，并保持与完整 YAML 视图无损同步）；在「扩展中心」列表卡片与详情页「技术规格」呈现声明指标、参考因子预设与参数预设；升级「结果分析」动态评价器页签与报告块全面支持中英文双语切换，清理 `EngineeringTabView` 中 `0.x` 遗留 `env.co2` / `factor_version` / `rel.*` 死占位卡片与冗余文案，同步中英文指南并将仓库产品版本升至 `1.12.0`。
- **解决了什么问题**：在不反向污染设备模型与建模画布的前提下，让任意领域评价器与一体化算法都能在运行前透明声明指标、分发 Copy-on-Pick 参考预设并类型化绑定画布实体与动态时序因子，同时实现跨语言一致的自描述评价报告展示与导出。
- **版本进展到哪里**：`1.12.0`（`S1–S4`）已全部交付；下一里程碑按 [Roadmap](roadmap.md) 推进 **`2.0.0`**。

## `1.11.0` — MCP 面向外部 Agent 的信息架构、渐进式披露与自纠正升级（`S1–S3`）

### 2026-12-16 — 渐进式摘要、单源诊断目录、8 个内置 Prompts、工具标注、导航资源与核心 `outputSchema` 全栈交付（`S1–S3`）

- **什么时候完成**：2026-12-16，分三个切片（`S1` 接入引导、精确 `inputSchema`、草稿命令单源发现与默认摘要视图 PR #152 → `S2` 仓内单源诊断文案目录、任务日志公开投影、8 个严格校验 Prompts 与 59 工具 `annotations` → `S3` 5 份导航资源、`resources/templates/list`、14 工具精简 `outputSchema`、Skill 与双语文档收口及升版 `1.11.0`）完成交付。
- **更新了什么**：
  - **接入引导、精确参数契约与草稿命令单源发现（`S1`）**：将 `initialize.instructions` 升级为含核心概念、当前凭证计算授权范围、导航资源与写前准则的紧凑操作指南（≤ 2,000 字符）；精确对齐 `profile_ref`、`generator_recipe`、`evaluation`（含 `absolute`/`reference`/`difference` 比较与纯数字付款比例）、四类配置文档工具（`PlanningConfig` 无文档头）及 14 种草稿命令枚举；新增只读工具 `get_draft_command_schema`（基于 `application/projects/draft_commands.py` 单一规格源），退役 `model.upsert_device.kind` 别名并收紧 `model.clone_prototype` 互斥校验；对 `get_platform_semantics`、`list_enabled_devices`、`list_available_plugins`、`get_project`、`get_task_result`、`get_local_artifact` 全面切换默认摘要、按需展开与统一选择器契约。
  - **单源诊断目录、任务日志公开边界、8 个 Prompts 与 59 工具 `annotations`（`S2`）**：建立 `contracts/diagnostics/messages-1.0.0.json` 供前端 i18n 与 `/api/mcp` 共同消费（保留 HTTP REST 8 字段信封与领域层无文案边界）；实现标准 `Diagnostic`、任务运行日志（`public_diagnostics_only=True`，`stack_trace` 恒为 `null`）与制品构建诊断三类严格分流，并修复草稿/配置校验的 `params.detail` 与精确 `location.field`；重构并交付 8 个严格参数校验的内置 Prompts（拆分 `author_device_model` 与 `author_algorithm_plugin`，移除旧合并名 `author_device_or_plugin`）；为全部 59 个工具补充准确的 MCP `annotations`。
  - **只读导航资源、资源模板、14 工具精简 `outputSchema` 与 Skill/文档同步（`S3`）**：新增 5 份 `text/markdown` 只读导航资源 `pies://guide/{start,concepts,modeling,results,extensions}`，实现 `resources/templates/list` 暴露 `pies://manual/{locale}/{doc_id}`；为 14 个高频衔接核心工具补齐 Draft 2020-12 精简 `outputSchema`（完整 `tools/list` 响应严格控制在 65,000 字符预算内）；同步更新官方 `pies-mcp-workflow` Skill、双语更新日志/路线图与使用者指南，并将产品版本升至 `1.11.0`。
- **解决了什么问题**：解决通用外部 Agent 在无源码、无预装 Skill 条件下接入 `/api/mcp` 时上下文膨胀、参数盲猜、报错信息缺失具体字段与修复建议以及工具读写/破坏性语义不透明的问题。
- **版本进展到哪里**：`1.11.0`（`S1–S3`）已全部交付；下一里程碑按 [Roadmap](roadmap.md) 推进 **`2.0.0`**。

## `1.10.0` — 数据生成器与数据集 DAG 整体拓扑生成重构（`S1–S4`）

### 2026-12-15 — 退役运行期预测器，引入独立数据生成器、四字段项目基线与工作台全栈交付（`S1–S4`）

- **什么时候完成**：2026-12-15，按 `ADR-0021` 分四个切片（`S1` 宪法与公开契约 PR #144 → `S2` 后端核心与迁移 PR #145 → `S3` 官方 4 款数据生成器插件、市场/网关、项目包与克隆重映射及 MCP 工具 PR #146 → `S4` 前端工作台、双语用户文档与 Playwright 端到端回归）完成交付。
- **更新了什么**：
  - **四字段项目基线与 12 字段计算配置**：将运营年限（`operation_years`）上移至项目创建期不可变四字段基线，任务提交评价参数自动继承并校验 `evaluation.operation_years == project_baseline.operation_years`；退役运行期 `predictor`、`predictions[]`、`data_predict` 与硬编码 `/sample` 样例入口，`CalculationConfig` 精简为 12 个必需顶层字段。
  - **数据生成器 DAG 与异步整体拓扑生成**：引入 `data_generator` 插件家族与 `data_raw` 源模式（仅作生成器上游，禁止直绑设备端口），数据集支持静态输出列声明、反环依赖校验（`400 DATA-DAG-001`）、下游引用删除保护（`409 DATA-DAG-002`）以及异步整体拓扑重新生成与原子版本发布；`data_repeat` 保持固定周期纯取模语义，闰年日历对齐与年度增长统一由数据生成器输出 `data_full`。
  - **官方 5 款数据生成器插件、项目包/克隆与 MCP 工具**：交付 `ies.data_generator.sample_load@1.0.0`、`ies.data_generator.tou_tariff@1.0.0`、`ies.data_generator.naive@1.0.0`、`ies.data_generator.seasonal_joint@1.0.0` 与跨分辨率重采样插件 `ies.data_generator.resample@1.0.0`；项目克隆与项目包导出/导入支持两类传递上游闭包与历史版本拓扑重映射（导入免预装 `data_generator` 插件）；MCP 新增 4 个数据生成器管理与整体重新生成工具。
  - **前端数据管理工作台与双语文档**：在数据管理页交付 Schema 驱动的「插入/编辑数据生成器」弹窗（支持标量、单列与多列数组上游引用及环路防护、静态输出预览）、「重新生成全部」异步进度与实时过期提示、数据集安全删除，并同步更新系统建模、计算配置、任务中心、扩展中心、双语使用者指南与 MCP Skill。
- **解决了什么问题**：消除“预测器”定位模糊与求解期隐式数据加工带来的追溯和理解成本，让数据合成、外推与预测前置为显式、不可变、可复现的数据集 DAG 版本。
- **版本进展到哪里**：`1.10.0`（`S1–S4`）已全部交付；下一里程碑按 [Roadmap](roadmap.md) 推进 **`2.0.0`**。

## `1.9.0` — 自包含设备原型契约、Copy-on-Drop 节点与分层设备库管理

### 2026-12-14 — 运行时标识统一为 pIES

- **什么时候完成**：2026-12-14，`1.9.0` 产品验收与打磨阶段。
- **更新了什么**：
  - 环境变量前缀 `IESPLAN_` 统一改为 `PIES_`（如 `PIES_SECRET_KEY`、`PIES_DB_URL`、`PIES_DEFAULT_ADMIN_PASSWORD`），涵盖后端配置、Dockerfile、`docker-compose.yml`、`README` 与部署文档。
  - 默认值同步更名：种子管理员初始密码 `pies-admin-initial`，数据库名/用户/开发密码 `pies` / `pies` / `pies_dev_password`，E2E 默认管理员改密后密码 `Pies-Admin-2026!`。
  - 对外可见名称统一：`/api/readyz` 与根路径的服务名为 `pies`，数据集 CSV 模板文件名前缀为 `pies_`，项目包 `exporter` 为 `pies`，设备模型 Schema `$id` 为 `ies.device-model/1.0.0`，前端本地存储键前缀为 `pies.`，前端包名为 `pies-frontend`。
  - Python 包名与目录 `iesplan` 保持不变，仅属内部实现标识。
- **解决了什么问题**：消除登录密码、环境变量、接口与浏览器存储中残留的旧产品名 `iesplan`。
- **升级须知**：沿用旧部署须把环境变量改为 `PIES_` 前缀；旧数据库名/用户默认值已变，既有部署需显式设置 `PIES_DB_*` 或迁移数据库；浏览器本地偏好（语言、主题、会话标记）需重新设置，重新登录一次即可。
- **版本进展到哪里**：`1.9.0` 仍处于产品验收与打磨阶段。

### 2026-12-14 — 跨分辨率设备示例入库与筛选、管理页按需隔离远端请求

- **什么时候完成**：2026-12-14，`1.9.0` 产品验收与打磨阶段。
- **更新了什么**：
  - 设备 Copy-on-Drop 克隆与显式导入候选示例 CSV（`datasets/import-seed`）统一按附件原分辨率入库并按 `conversion_note` 幂等去重；与项目基线分辨率不匹配时保持设备槽位未绑定并返回 `unbound_notices`，不静默重采样。
  - 系统建模设备侧栏的数据与电价下拉选项仅展示与项目分辨率一致的序列；候选示例列表先汇总全部已导入来源再过滤可绑定项，对已入库但不匹配的示例标注“已导入（分辨率不匹配，不可绑定）”。
  - 数据管理页新增默认勾选的「隐藏分辨率不匹配的数据」复选框与一键「显示全部数据」按钮，取消勾选后可查看带「分辨率不匹配」徽标的跨分辨率数据。
  - 扩展中心「源与审批」刷新及审批/拒绝/下架操作仅刷新本地设置与目录，远端市场索引改为进入或刷新「市场与已安装」时按需拉取；设备原型解析器对缺失电价 `path` 字段返回可读诊断（200 `valid=false` / 400），消除 500。
- **解决了什么问题**：保留工程师查看跨分辨率示例数据的自由度同时防止误绑，消除先克隆与先手工导入的结果不一致，并避免联网模式下管理页本地操作触发无关远端市场索引请求或非法价格包触发 500。
- **版本进展到哪里**：`1.9.0` 仍处于产品验收与打磨阶段，保持现有单路径设备包公开契约不变。

### 2026-12-14 — 顶部导航与管理页签收敛

- **什么时候完成**：2026-12-14，`1.9.0` 产品验收与打磨阶段。
- **更新了什么**：
  - 顶部导航精简，“自定义”入口更名为“扩展中心”；管理员的“源与审批”并入扩展中心页签（`/custom?tab=admin`），“审计日志”并入设置页签（`/settings?tab=audit`），旧路径 `/admin`、`/admin/ecosystem`、`/admin/audit` 自动重定向。
  - 未登录直接打开带页签的链接时，登录后回到原页签（保留路径、查询参数与锚点），普通工程师仍只能看到普通页签。
  - “源与审批”与“市场与已安装”共用同一份本地目录，审批、拒绝、下架与手动刷新后立即一致，不再需要手动刷新；同时消除管理页首次打开时的重复读取。
  - 画布上存量/新增设备的徽标与边框对比度增强。
- **解决了什么问题**：减少入口分散，避免书签登录后丢失页签，并修复管理员下架设备后本地市场仍显示该卡片的问题。
- **版本进展到哪里**：`1.9.0` 仍处于产品验收与打磨阶段，未改变公开契约与后端规则。

### 2026-12-13 — 官方生成器 `1.3.1` 升级同步、离线插件升级说明与财务三件套单位校验收口

- **什么时候完成**：2026-12-13，在 `1.9.0` 单源公开格式收敛合入后完成收尾修订与回归验证。
- **更新了什么**：
  - 将现行双语使用者指南（计算配置、概念与限制）与离线套件说明中的官方 MILP 生成器引用统一更新为 `ies.generator.highs_milp@1.3.1`（优化按月阶梯电价分段变量与上界缩放策略，改善不同计费单位下的 MPS 矩阵数值条件并保障 `on_demand_mutex` 可行性），并同步更新主仓 `README.md` / `README.en.md` 的当前产品版本说明（`1.9.0` / 最新正式发布 `1.3.0`）。
  - 在中英文管理与故障排查指南补充既有实例（全新部署 / 联网既有实例 / 离线既有实例）升级官方插件的显式操作步骤及 `docker compose cp` 提取命令，不改动一次性冷启动初始化机制。
  - 收紧 `backend/iesplan/finance/triplet.py::_normalized_unit()` 为严格纯单位语法校验（调用 `iesplan.core.unitparse.parse_unit_string`），统一覆盖 `Money`、`SeriesMeta` 与 `AmountDefinition`，拒绝夹带数值前缀的非法单位串（如 `0.35元/kW`、`1450 CNY/kW`、`25 °C`），保留既有币种匹配、比例单位与通用 `normalize_unit()` 行为不变。
- **解决了什么问题**：消除现行文档与已发布官方套件 `1.3.1` 之间的版本号滞后，补齐离线既有实例升级官方插件的可执行手册，并堵住财务三件套与装配经济字段接受带数值前缀单位字符串的校验缺口。
- **版本进展到哪里**：`1.9.0` 专项代码与文档整改收尾完成，转入工程案例驱动的产品验收与打磨。

### 2026-12-13 — 统一 Market 公开契约来源与单源公开格式收敛

后端、投稿网关和市场工具直接导入同一份公开格式规则与 Schema，并将公开纯单位串语法（1–64 字符、禁括号与数值前缀、仿射温度 `°C`/`F` 仅独立使用且温差复合单位统一使用 `K`）、产物交付限制（设备包 `≤16 MiB` 压缩 / `≤64 MiB` 解压 / `≤200` 文件；插件包 `≤50 MiB` 压缩 / `≤200 MiB` 解压 / `≤1,000` 条目；文档与媒体限额）、设备标签上限、版本约束语法解析及自带 CSV Schema 声明收敛至 `contracts/public_format.py` 单源；同时统一 Market 单产物打包器，避免 PR 校验与索引构建重复压缩或口径漂移。独立 Market 通过固定的 pIES 提交引用契约，消除两仓副本漂移。此调整沿用 `1.9.0` 的公开格式版本。

### 2026-12-12 — 自包含预制原型、无 `device_id` 多列共享数据绑定与分层设备库全栈对齐（`S1–S4`）

- **什么时候完成**：2026-12-12 按 `ADR-0020` 分四个切片（`S1` 契约规范 PR #126 → `S2/S3` 后端权威契约、官方 `.device.zip` 原型与插件升级 PR #127 → `S4` 前端工作台、生态校验接口、MCP/Skill、示范包、双语文档与端到端回归）完成开发与验收，正式交付 **`1.9.0`**。
- **更新了什么**：
  - **自包含设备原型与 Copy-on-Drop 契约（`S1`–`S2`）**：
    - 退役独立 `inputs` 模板实例化层、`_N` 项目私有模型表与遗留 `/model/new`、`/model-templates`、`/projects/{pid}/models`、`/registry/device-types` 入口，将设备模型升级为与项目画布节点同构的自包含原型（携带 `device.category`、`device.tier`、`properties`、`interfaces`、`equations`、默认 `asset_origin`、同构默认 `economics` 与可选自带初始数据/价格序列 CSV），市场与本地导入支持原子 `.device.zip` 包及单文件 `.device.yaml`；引入轻量管理字段（`in_palette` / `pinned` / 6 大工程分类 / 标签）。
    - 画布克隆命令 `model.clone_prototype` 执行 **Copy-on-Drop**，将原型完整深拷贝为项目内自包含节点（仅保留只读 `source_prototype` 溯源，同分辨率自带序列自动以 `prototype_seed` 入库绑定，跨分辨率触发 `unbound_notices` 提示），彻底解除对全局设备库的运行时依赖与卸载锁；同步新增 `model.duplicate_device` 与 `POST /devices/{name}/save-to-library`（显式另存为 `user.<ns>.device.<slug>`）。
    - `ies.device-data` CSV 彻底解除 `# device_id` 强绑定，改为按 `resolution` 与兼容 `unit` 匹配任意 `predefined` 接口并在设备节点侧显式声明 `column`；同步通过迁移 `v1_9_0_self_contained_prototypes` 清理旧表并保留历史已封存 `Evidence` 只读不可变。
  - **官方原型包升级与核心插件对齐（`S3`）**：
    - 将全部官方设备升级为 `r3` 自包含原型并打包 `.device.zip`（含可选自带初始数据与参考默认 `economics`）；同步升级 `ies.generator.highs_milp@1.3.0`、`ies.evaluator.finance@1.2.0`、`ies.algorithm.economic_dispatch@1.1.0`（配套 `ies.predictor.naive@1.0.0`、`ies.solver.highs@1.16.1`）以直接消费项目画布自包含节点事实，声明 `compatibility.pies >= 1.9.0,<2.0.0`。
  - **前端工作台、生态校验与交付物对齐（`S4`）**：
    - 重构「系统建模」工作台：左侧改为“置顶常用 + 六大分类”分级折叠设备原型选框及「+ 从设备库挑选更多…」全量抽屉（支持调整置顶/选框常驻）；画布直读节点自身 `interfaces` 渲染端口与连线；右侧「编辑设备」扩展为「物理与数据 / 经济参数 / 高级（端口与方程）」三选项卡，支持多列数据集 `column` 下拉绑定、默认锁定防误改的高级端口/方程解锁微调、节点克隆与另存入库。
    - 升级「自定义（模型与算法）」工作区与后端静态校验路由（`POST /api/ecosystem/device-models/validate` & `validate-package`），支持 `.device.zip` 校验/导入/导出、设备模型多维筛选（分类/层级/载能/含默认经济）、`default economics` 摘要展示及二级详情页自带初始数据下载预览；同步更新 MCP Prompts、官方 Workflow Skill、两份离线示范包、双语使用者指南与 Playwright 端到端测试集。
- **解决了什么问题**：消除了“模板参数实例化 → 抽象设备类型 → 项目实例”三层间接抽象以及全局设备模型卸载锁造成的维护和建模摩擦，同时通过分级设备选框和全量设备库避免专有设备积累后画布面板杂乱膨胀。
- **版本进展到哪里**：`1.9.0`（`S1–S4`）已全部交付；下一里程碑按 [Roadmap](roadmap.md) 推进 **`2.0.0`**（公开契约冻结、正式兼容与迁移政策及首个面向公众发布的版本）。

## `1.8.0` — 设备内聚经济建模与地区通用财税配置重构

### 2026-12-11 — 设备内聚经济二分、地区通用财税预设、官方插件升级与全栈对齐（`S1–S4`）

- **什么时候完成**：2026-12-10 至 2026-12-12 按 `ADR-0019` 分四个切片（`S1` 契约规范 PR #122 → `S2/S3` 后端权威契约与官方核心插件 PR #123 → `S4` 前端工作台、项目包/MCP/示范包与双语文档对齐）完成开发与验收，正式交付 **`1.8.0`**。
- **更新了什么**：
  - **设备内聚经济与地区通用财税契约（`S1`–`S2`）**：
    - 装配设备实例内聚 `devices.<id>.economics` 并按 `asset_origin` 严格二分：已建设备（含虚拟边界设备）仅配置单向非负端口的 `energy_tariffs`（`constant` / `time_series` / `monthly_daily` 跨月兼容单位自动换算 / `monthly_tiered` 按月累计梯度计价与负电价月内带符号冲减）及可选 `max_capacity_charge`；新建设备仅配置多科目 `construction[]`（每项含 `fixed` + `linear[]` 并绑定 `capital` 科目）与混合相加 `maintenance[]`（`annual_constant` / `annual_series` / `interface_flow`）；归属 `optional` 建设单元时未建自动归零并强制外部端口零流量。
    - 地区通用 `FinanceProfile` / `FinanceOverrides` / `EffectiveFinanceConfig` 剥离设备造价与能源价格目录，收敛为 `tax_categories`（`operating` / `capital`）、`credit_pools`、`surtaxes`（无环 DAG）、`income_tax`（账面直线折旧与期末残值自动回收 `salvage_recoveries` 严格独立于 `income_tax.enabled`）及项目级可选全局 `amounts` / `cash_movements` / `assets` / `net_cashflows`；通过迁移 `v1_8_0_device_bound_economics` 退役旧 `finance_types`、`energy_prices`、`demand_charges`、`tax_rules`、独立绑定表与任务提交期 `maintenance_expenses`（历史已封存 `Evidence` 原样只读保留）。
    - 更新 `ies.financial-evaluation@1.0.0`、`platform-semantics-1.0.0` 与封存 Excel 导出，新增/对齐 `cost_items`（`经济明细`）、`monthly_tiered_bills`（`阶梯计价账单`）、`salvage_recoveries`（`期末残值回收`）、`tax_cash.vat_categories`（`科目级增值税`）与 `tax_cash.depreciation`。
  - **官方核心插件升级与手算等价核对（`S3`）**：
    - 升级官方生成器至 **`ies.generator.highs_milp@1.2.0`**、主财务评价器至 **`ies.evaluator.finance@1.1.0`**（配套 `ies.solver.highs@1.16.1`、`ies.predictor.naive@1.0.0`），完整实现多科目建设费、混合维护费、带符号能源月结算、凸阶梯零整数连续分段包络与非凸阶梯精确分段编码、可选建门控及期末残值自动回收，并通过全量手算口径一致核对。
  - **前端工作台、生态交付与双语文档对齐（`S4`）**：
    - 在系统建模设备侧栏采用「物理参数 / 经济参数」双选项卡内聚呈现表单与 YAML 双模式经济配置（已建设备仅列画布已连线单向端口、按物理流向自动确定购入/外售、价格序列统一下拉选择绑定、含非凸 `monthly_tiered` 求解性能提示），移除独立的「成本与计费绑定」页面；退役遗留的项目级手工「绑定到项目」操作（`dataset.bind` / `dataset_bindings`），以系统建模设备引用为唯一权威（天然支持同一设备数据或价格序列被多个设备/端口复用），数据管理页与版本历史实时展示每个数据集被引用的具体设备与接口/端口；计算配置页统一升级为「表单编辑 / 完整 YAML 文档」双视图（移除下方重复的高级设置卡片，将 `outputs` 收拢至基础参数）；财务配置页统一采用 YAML 文本编辑与只读展示（兼容粘贴 JSON，中文译名统一为「地区财税预设」）；任务提交页移除旧维护支出清单并新增可视化 `absolute` / `difference` 对比切换与已完成基准任务下拉选择器；结果页与导出同步呈现新封存账单与台账。
    - 同步对齐项目 `.zip` 包导入导出、MCP 工具与官方 Skill、两份离线园区示范包及中英文使用者指南与更新日志；明确管理员账号兼任工程师（二合一）能力：管理员可创建、导入、克隆与持有本人项目并在单账号本地部署下仅配 1 枚 MCP 凭证完成全流程建模计算，同时对他人项目保持只读与生命周期管理边界且 `/admin` 管理操作继续在 MCP 层硬性禁止；统一中文界面财务税目/VAT/预设用语翻译，将开放生态「市场与已安装」拆分为「设备模型」与「算法插件」独立二级页签并新增制品二级详情页（`/custom/artifacts/:kind/:artifactId`），支持查看 25 个官方模型与插件的双语功能介绍、近期更新记录、矢量结构配图（含点击放大灯箱）及技术规格参数。
- **解决了什么问题**：消除了设备造价、周期维护与端口能源价格跨四处页面分散配置及地区财税预设混入项目设备细节造成的建模割裂与维护负担，使新建/已建经济语义、非凸梯度计价提示、账面折旧与期末残值回收形成单一清晰契约闭环。
- **版本进展到哪里**：`1.8.0`（`S1–S4`）已全部交付；下一里程碑按 [Roadmap](roadmap.md) 推进 **`1.9.0`**（自包含设备原型契约与设备库管理系统），随后进入 **`2.0.0`**（公开契约冻结与面向公众发布）。

## `1.7.0` — 全流程工程案例回归、稳定性验收与长周期 MILP 求解加速

### 2026-12-10 — 全流程工程体验修复、长周期 MILP 结构加速与 `1.7.0` 升版收口

- **什么时候完成**：2026-12-07 至 2026-12-10 分阶段完成全流程稳定性与交互缺陷清零（PR #118）、结构化 MILP 性能专项升级（PR #119）、Docker 全栈测试与 CI 门禁验收，正式交付 **`1.7.0`**。
- **更新了什么**：
  - **全流程工程稳定性、交互与计算契约修复（PR #118）**：
    - 后端与任务编排：为 `job_runner` 阶段容器增加实例级命名空间隔离；非零退出时透传容器 stderr 摘要并在 OOM 缺失信号号时归一为 `signal 9`；项目 `.zip` 二次导出完整保留 `imported_evidence` 与证据清单；完善 `validate_project` 的 `outputs.series`/`metrics` 与端口方向检查；修复数据集 `created_by` 归属、Excel Summary 单位换算说明单元格与 `baseline_start_year` 范围校验；为 MCP `update_project_draft` 补充命令包 schema 文档与命令索引定位。
    - 前端工作台与导出体验：系统建模画布选中设备卡片时自动高亮全部相连入出边（加粗、载能柔光晕、源→汇方向流动脉冲、层级置顶与无关连线淡化，选中单边同步强调，点空白画布复原并兼容减弱动效）；显式声明 `color-scheme: only light/dark` 与 `darkreader-lock` 防止浏览器自动深色模式及反色插件覆盖原生浅色主题；移除设备属性侧栏删除按钮的冗余红字覆写以恢复危险按钮高对比纯白文字；成本绑定页新增 `cost_occurrence` 表单编辑；将导出接口客户端超时由 60s 提升至 300s 以匹配 Nginx 代理超时；设备 YAML 编辑禁用长公式自动折行；结果页接入 `adopt` / `reference` 选择态操作；生态校验错误透出可读明细；帮助中心新增实时检索与章节命中列表，并在顶部切换中英文时同步切换当前帮助章节内容；全站密码输入框统一内置右侧可见切换按钮；计算配置页结构化参数点击「在 JSON 中编辑」就地展开双向同步的行内 JSON 编辑器并支持语法报错拦截；管理员顶栏隐藏「项目列表」并默认进入账号管理（同步补齐后端项目包导入的管理员权限拦截）；折线图对完全重合曲线做等价类折叠提示。
    - 计算与求解核心：升级官方求解器插件至 `ies.solver.highs@1.16.1`（底层 HiGHS 1.16.1，兼容 `pIES >= 1.7.0,<2.0.0`），支持大规模并行稀疏 Cholesky 内点法（`hipo`）、通用双成员 MPS SOS1 精确零界分支、求解子进程墙钟时限与原模型可行性严格核验；升级官方生成器插件至 `ies.generator.highs_milp@1.1.0`（兼容 `pIES >= 1.7.0,<2.0.0` 以匹配 `ies.variable-map` 新增 `fixed_values`/`affine_values` 还原记录），引入结构化代数预解与装配期固定列直接代换，并补齐 `presolve_fixed=False/True` 经 `ResultAdapter` 还原的端到端等价对照测试；参考求解器升级至 `ies.solver.highspy_ref@1.1.0`（`highspy==1.16.1`）。
  - **长周期 MILP 生成器向量化与求解加速（PR #119）**：
    - 生成器（Stage 1）：对重复时域方程展开、106-bit 双双精度外向舍入批量边界传播、紧凑槽位单位映射、稀疏矩阵整理/预解冻结及 MPS/来源/加速元数据流式输出全面向量化，在保留补偿求和、精确固定判定、病态行/SOS1 保护及 1 年算例逐字节等价的前提下，将 25 年长周期建模耗时缩短 1.88x–6.00x。
    - 求解器（Stage 2 & Stage 3A）：对不超过 200,000 对互斥约束的模型在 Round-0 松弛阶段通过 CSC 向量化提取并仅向临时均衡句柄添加数值筛选后的局部凸包割（不污染主句柄内存），并经 `_tighter_valid_bound` 保留有效全局对偶界；对不超过 2,000,000 未预解行的 Benders LP 子问题启用基复用与 Dual Simplex 热启动、`leaving_lower_bd` / 塌缩基保护、`warm_polish` 容量精修，并确保最终 crossover 精修后同步重算 `rel_gap`、对偶界与收敛状态保持严格一致。
  - **全栈版本与核心插件对齐**：将 `backend`、`job_runner`、`market`、`market_gateway` 与帮助中心元数据统一升级至 **`1.7.0`**，同步更新离线示范项目包与官方套件核心插件版本（`ies.generator.highs_milp@1.1.0`、`ies.solver.highs@1.16.1`、`ies.solver.highspy_ref@1.1.0`）。
- **解决了什么问题**：清零了多场景端到端回归暴露的编排、校验、导出、交互与大算例求解稳定性缺陷，显著缩短长周期综合能源规划模型的生成与松弛求解等待时间，并降低超大规模求解的峰值内存占用。
- **版本进展到哪里**：`1.7.0` 已全部交付并升版收口；下一里程碑按 [Roadmap](roadmap.md) 推进 **`1.8.0`**（设备内聚经济建模与地区通用财税配置重构）。

### 2026-12-07 — 无人工容量上界的税务建模与长时域求解保解

- **什么时候完成**：2026-12-07 完成官方生成器与 HiGHS 求解插件修复、Docker 定向回归和完整长时域模型的求解及还原复核。
- **更新了什么**：税务正负拆分可通过标准 SOS1 精确表达无界成员，无需为这类关系添加人工容量上界；官方求解插件在加速关闭时也执行 SOS1，保留原始列序。大模型先构造并核查可行候选，再恢复原域搜索，超大连续根问题使用 PDLP；内部墙钟预算包含原生预处理，截止时只发布最后完整状态。
- **解决了什么问题**：修复无界税基导致构模中断、大模型迟迟不能返回可行输出、SOS 列名哈希造成改界卡顿，以及歧义整数分支提前终止搜索的问题；CLI 按真实步骤记录读模、初始状态写出和运行错误。未完成迭代点不作为解或最优界，正常限时有候选时明确输出 `feasible/time_limit`，不宣称最优；外部取消、容器超时与 OOM 保留失败语义。
- **版本进展到哪里**：产品版本仍为 `1.6.0`；本条为 `1.7.0` 验收期插件修复，不表示完整 Web/MCP 发布验收通过。

### 2026-12-06 — 无调用代码与旧前端聚合层清理

- **什么时候完成**：2026-12-06 完成静态调用排查与 Docker 定向回归。
- **更新了什么**：删除不再被页面消费的旧 API 聚合层、闲置请求封装及配套类型、后端冗余辅助函数与常量、官方生成器的无调用辅助函数；结果读取、逐时曲线、评价器重试与导出测试直接覆盖当前公开入口。
- **测试清理**：移除依赖退役契约的两个独立冒烟脚本、默认跳过且仍假定内置插件存在的旧 HTTP 套件，以及已由现行计算配置和财务全链验收覆盖的永久跳过场景；将有效响应形状断言合入常跑 HTTP 门禁与领域 API 测试，清理重复聚合层测试、过期跳过分支及宽松的旧返回形状断言。
- **解决了什么问题**：减少失去调用方的实现与重复声明，使维护与回归覆盖对应实际运行路径。
- **版本进展到哪里**：产品版本保持 `1.6.0`，现有用户操作与 HTTP、MCP、插件文件契约保持一致。

## `1.6.0` — 前端视觉设计与交互体验升级

### 2026-12-06 — 全站视觉设计体系、双主题重塑、全页面交互精修与 `1.6.0` 升版收口

- **什么时候完成**：2026-12-05 至 2026-12-06 分阶段（S1 全站 60 图视觉审计 → S2 设计令牌与核心工作台样板 → S3/S4 全站剩余页面与通用组件精修 → S5 Showcase 刷新与版本收口）完成实现、Docker 全栈回归、Playwright 真浏览器验收与独立视觉 QA，正式交付 **`1.6.0`**。
- **更新了什么**：
  - 沉淀统一设计规范 `frontend/DESIGN.md` 与单一令牌源 `frontend/src/styles.css`：确立浅色中性冷灰底板（`#F5F7FA`）+ 纯白卡片 + 克制边框（`#E2E6ED`）与深色低蓝偏 3 阶炭灰表面阶梯（`#0F141C → #161D27 → #1E2734`），深色主按钮回归沉稳实心品牌蓝配纯白字，所有文字链接与激活态统一使用高对比亮蓝 `--ies-primary-text` 保障 WCAG AA ≥ 4.5:1；引入独立科研数据色板（`--ies-viz-*`）与载能语义色板（`--ies-carrier-*`）；
  - 重塑核心工作台与结果分析（S2，PR #113）：优化登录页、全局顶栏、项目列表分段筛选与状态色；改进系统建模画布端口/连线避让、设备库紧凑密度与深色网格对比度；财务配置接入阅读带与折叠只读快照；校验页修复诊断插值与去告警套娃；任务中心去重诊断并内联展示冻结快照/配置 revision；结果总览与财务/工程页重做扁平 KPI 条、全宽现金流图、载能色曲线与重合曲线交替虚线提示；
  - 全面打磨其余工作台与管理后台页面（S3/S4，PR #114）：新增统一可访问 `<FileInput>` 与行级 `danger-outline` 变体，强制全站唯一 `<h1>` 层级与表格操作列右对齐；精修数据管理、计算配置（基础参数前置与紧凑编排）、规划配置（目标→变量→约束→系统方程顺排与独立保存提示）、成本绑定（无成本设备单行化与中文枚举映射）、新建模型、定制中心（居中 1280px、紧凑市场行卡、健康构建日志折叠）、系统设置（居中去套卡与分区）、账号管理、审计日志（精确到秒时间与统一页头刷新）、生态治理（设置限宽与表操作防折行）及帮助中心（居中三栏表面分层、单 `<h1>` 与右侧黏性本页目录 TOC）；
  - 零新增前端运行时依赖，零后端 API/插件/评价器/MCP 契约变更；刷新 README 实景 Showcase 截图与工作流演示动图，并将 `backend`、`job_runner`、`market`、`market_gateway` 与帮助中心元数据全栈统一升级至 **`1.6.0`**。
- **解决了什么问题**：系统性消除全站跨页宽度割裂、深色粉彩主按钮眩光、多主按钮冲突、卡片套卡片、原生未样式化文件控件、表格按钮折行塌陷、内部枚举原码裸露与首屏图表裁切等视觉与交互债，使 pIES 具备清晰克制、高密可读的工程科研工作台质感。
- **版本进展到哪里**：`1.6.0`（S1～S5）已全部交付并升版；下一里程碑按 [Roadmap](roadmap.md) 推进 **`1.7.0`**（全流程工程案例回归与稳定性验收）。

## `1.5.0` — MCP 开放协同工作流

### 2026-12-05 — 多评价器结果动态顶层页签（`?tab=eval:<evaluator>`）

- **什么时候完成**：2026-12-05 完成结果页多评价器动态顶层页签改造、前端单测与双评价器 Playwright 真浏览器验收。
- **更新了什么**：
  - 扩展 `frontend/src/features/results/chartMappers.ts` 中的 `ResultTab` 与 URL 解析逻辑，支持 `eval:<evaluator>` 动态评价器页签直达与重载恢复；
  - `ResultsPage.tsx` 为每个 `ies.evaluation-report@1.0.0` 自描述评价报告在「工程与曲线」与「导出」之间动态生成独立顶层页签（标题取报告 `title || evaluator`）；总览页不再纵向堆叠多份评价器报告正文，改为在并联评价器执行状态条目中提供「查看报告 / View report」跳转按钮，并在切换至不含该评价器的任务时平滑回落到总览页；
  - 同步更新双语用户指南（`results-and-exports.md`）与单测/Playwright E2E（覆盖双评价器隔离展示、按钮跳转、URL 重载与缺失页签回落）。
- **解决了什么问题**：解决单任务挂载多个评价器插件时报告全部堆叠在总览页导致页面冗长、难以独立浏览的问题，使第三方评价器与财务评价器具备同等级的独立结果页签体验。
- **版本进展到哪里**：`1.5.0` 功能与交互收口全部完成，下一阶段进入 `1.6.0` 前端视觉设计与交互体验升级。

### 2026-12-05 — `1.5.0` 功能封板前二轮收敛：彻底退役内置四维评估、收敛自由 `task_params` 与修复评价器重试草稿载入

- **什么时候完成**：2026-12-05 完成内置四维评估体系彻底退役、架构宪法修订（`1.25.3`）、任务自由参数收敛与全栈 Docker 验收。
- **更新了什么**：
  - 彻底退役内置四维评估体系与 `report` 检查任务：删除 `backend/iesplan/metrics/`、`application/worker/report_cases.py`、`ResultAssessment` ORM/表、`result_index.assessment_id`、`/result/assess`、`/result/assessments`、`/result/check` 及 MCP 工具 `assess_task_result` / `create_result_check_task`；新增版本化迁移 `20261205_150_retire_builtin_assessment`（存在人工评估或 `report` 任务记录时显式中止报错，空或仅系统评估时清理 `result_index.assessment_id` 与 `result_assessments` 并更新 PostgreSQL `ck_tasks_type`）；Excel 导出简化为直接引用不可变 `evidence_package_id`，移除评估前置门槛；
  - 收敛任务提交 `config` 自由参数：仅允许 `config_revision`、`priority`、`deadline`，未知键显式拒绝（`400 TASK-REQ-001`），不再向计算快照或草稿工作输入写入无消费者的 `task_params`；
  - 修复 `evaluator_retry` 任务执行 `load-draft` 时工作区 `task_type` 一律回退为 `calc` 的缺陷，改为经重试指令还原源任务的真实计算类型（`calc` / `optimization`）；
  - 清理剩余前端死字段/文案/样式（结果视图 `best` / `plan_summary`、未用 i18n 键与不确定性单选卡片 CSS），前端结果页第五页签收敛为“导出”；经用户批准将双语《架构宪法》修订至 `1.25.3`（§4.7 明确专业增值计算与评价能力通过开放算法与 `evaluator` 插件扩展，跨项目/跨任务组合编排可由外部 MCP/API 完成），同步更新双语手册与官方 MCP Skill。
- **解决了什么问题**：彻底清除平台核心中依赖已退役蒙特卡洛样本体系的硬编码四维评估逻辑与第二套无消费计算参数入口，统一由开放 `evaluator` 插件与封存 `solver_summary` 承担结果解释职责，并简化 Excel 导出链路。
- **版本进展到哪里**：`1.5.0` 功能封板全部架构收敛完成，产品版本保持 `1.5.0`，下一阶段按 [Roadmap](roadmap.md) 推进 `1.6.0`（前端视觉设计与交互体验升级）。

### 2026-12-05 — `1.5.0` 功能封板前架构收敛：退役遗留批量/不确定性任务体系与单任务多候选解残留

- **什么时候完成**：2026-12-05 完成功能封板前全栈清理、架构宪法修订（`1.25.2`）、Docker 回归与 Playwright 真浏览器验收。
- **更新了什么**：
  - 统一将公开任务提交入口（REST `POST /api/projects/{id}/tasks`、前端任务表单与 MCP）收敛为 `calc` 与 `optimization`，退役历史专用批量/不确定性任务类型（`uncertainty`、批量 `analysis`、未实现异步 I/O 类型）、`sweeps`、`parent_task_id` 与旧业务结局（`partial_batch`、`no_feasible_multi_objective`），并将单项评价器重试子任务由复用的 `analysis` 正名为显式 `evaluator_retry`；
  - 新增版本化迁移 `20261205_150_retire_legacy_batch`：仅在 `uncertainty_snapshots`、`sample_tasks`、`sample_records` 均为空表时删除三张遗留表（含数据时显式中止报错拒绝静默删除），依据持久化 `object_refs` 将历史单项评价器重试任务正名为 `evaluator_retry`（其余退役任务类型或结局显式中止），并同步更新 PostgreSQL `ck_tasks_type` / `ck_tasks_outcome` 约束；
  - 收敛单解结果视图与选择边界至 `SINGLE_SOLUTION_ID = 0`（移除 `candidates` / `candidate_indices`、前端候选方案卡片、`map_business_outcome()` 与 `TASK_BASE_INFEASIBLE`，保留通用 `ScatterChart` 供 `ies.evaluation-report@1.0.0` 渲染），抽取前端 `shared/download.ts`，并将示范项目包 `campus-heat-pump.zip` / `campus-pv-gas.zip` 对齐至 `ies.generator.highs_milp@1.0.1` 与 `ies.solver.highs@1.7.3`；
  - 经用户批准将双语《架构宪法》修订至 `1.25.2`（§4.7 收敛为 `results`），删除已退役的 `backend/iesplan/analysis/` 与 `modules/analysis.md` 并同步更新双语开发者/使用者指南（帮助中心中英文各 50 章，共 100 章）。
- **解决了什么问题**：消除 `1.5.0` 功能封板前遗留的旧批量采样与单任务多候选解契约漂移，杜绝旧入口将 `uncertainty`/`analysis` 静默当作单次计算执行的风险，同时在进入 `1.6.0` 前端视觉美化前收口全部页面与文档边界。
- **版本进展到哪里**：`1.5.0` 功能封板清理完成，产品版本保持 `1.5.0`，下一阶段按 [Roadmap](roadmap.md) 推进 `1.6.0`（前端视觉设计与交互体验升级）。

### 2026-12-04 — 公共市场维护者联系邮箱、同版本更新原 PR 与 Webhook 邮件诊断协同

- **什么时候完成**：2026-12-04 完成公共市场投稿与维护者协同专项升级、全栈 Docker 验收与独立 `ThermalEng/pIES-Market` 同步准备。
- **更新了什么**：
  - 演进 `publishers-1.0.0`、`market-submission-1.0.0` 与 `market-index-1.0.0` 公开契约，将命名空间级 `email_digest` / `publisher_email_digest` 替换为经验证并显式同意公开的维护者邮箱 `email` / `maintainer_email`（保留制品 `sha256` 下载完整性校验；允许官方 `ies` 可选登记公开联系邮箱，继续禁止外部投稿 `ies.*`）；
  - 升级无状态投稿网关 `market_gateway/`：前置强制 `public_email_consent: true` 公开知情勾选；基于 `main` 精确版本目录执行不可变判重（`409`）；实现未注册命名空间单 Open PR 防抢注规则、基于 `main` `publishers.yaml` 的实时维护权交接、同版本 Open PR 追加提交原地更新（非 force-push 并清理遗留旧文件，返回 `200` `updated: true`）以及已关闭 PR 自动避让分支重提；新增 `POST /v1/webhooks/github`（独立 `GITHUB_WEBHOOK_SECRET` 验签与过时事件过滤），统一经 SMTP 发送 CI 失败精简诊断、PR 合入与 PR 关闭拒绝三类邮件；
  - 改造 `market/pies_market/check_pr.py`（`--base-ref`）解耦发布者停用（`status: suspended`）与历史制品下架（`delisted: true`），停用发布者不再破坏全市场构建与存量下架操作；在 `market/site/` 与 pIES 定制中心同步展示可点击的 `mailto:` 维护者联系入口与新建/更新 PR 结果反馈。
- **解决了什么问题**：打通“投稿 → CI 失败邮件诊断 → 本地修复同版本重提更新原 PR → 审核合入通知 → 公共市场公开联系维护者交流改进”的完整社区协同闭环，同时保持零数据库网关与不可信自检零密钥隔离边界。
- **版本进展到哪里**：属于 `1.5.0` 后的公共市场专项完善；产品版本保持 `1.5.0`，下一主线里程碑按 [Roadmap](roadmap.md) 推进 `1.6.0`。

### 2026-12-04 — `1.5.0` 切片 3：制品静态校验与标准入库审批继承、方法论型官方 Skill 包与 `1.5.0` 升版收口

- **什么时候完成**：2026-12-04 完成 `1.5.0-S3` 开发、Docker 后端/前端/Playwright 验收与全栈版本升版，正式交付 **`1.5.0`**。
- **更新了什么**：
  - 在 `application/ecosystem` 与 `/api/mcp` 接入分离的纯无副作用静态校验工具（`validate_device_model`、`validate_plugin_package`，支持 `yaml_text`/`yaml_base64` 与 `zip_base64`/结构化相对路径 `files` 映射，零数据库写入、零镜像构建）与本地生态标准入库及诊断查询与成员安装启用工具（`import_device_model`、`import_plugin_package`、`list_local_artifacts`、`get_local_artifact`、`install_local_artifact`），完整继承 `local_upload_requires_approval` 正交审批开关（需审批实例中非管理员入库进入 `pending` 待审队列不触发构建）、受控镜像构建、`--network=none` 离线自检、`409` 已就绪同版本冲突拒绝及 `build_failed` 同版本修复重传；
  - 新增仓库内单一来源 `skills/pies-mcp-workflow/` 纯方法论官方 Skill 包及构建期确定性 ZIP 生成器（`frontend/public/skills/pies-mcp-workflow.zip`），在 `SettingsPage` MCP 凭证卡片、帮助中心侧栏与中英文使用者指南提供下载入口，并通过自动化静态门禁守卫零复制 JSON Schema、零参数大字典、零独立校验脚本与零私有 API 客户端代码；
  - 同步双语使用者指南、更新日志与 Roadmap（迁出已交付 `1.5.0`），并将 `backend`、`job_runner`、`market`、`market_gateway` 与帮助中心元数据全栈统一升级至 **`1.5.0`**。
- **解决了什么问题**：补齐外部 AI 经 MCP 辅助编写、静态校验与合规提交设备模型及零 SDK 算法插件的最后一环，同时通过轻量方法论 Skill 与实时 MCP 发现机制避免多源规范漂移，完成 `1.5.0` 全部六大闭环验收。
- **版本进展到哪里**：`1.5.0`（`S1`～`S3`）已全部交付并升版；下一里程碑按 [Roadmap](roadmap.md) 推进 **`1.6.0`**（规划—运行闭环与专业评价生态）。

### 2026-12-03 — `1.5.0` 切片 2：MCP 项目建模与受控计算闭环、`conversion_note` 全链路及表格纯文本导出防护

- **什么时候完成**：2026-12-03 完成 `1.5.0-S2` 开发与 Docker 前后端及 Playwright 真浏览器验收（产品版本暂保持 **`1.4.0`**，待 `1.5.0-S3` 收口后统一升版 `1.5.0`）。
- **更新了什么**：
  - 在 `/api/mcp` 接入默认凭证可用的项目建模与后处理工具：项目新建/克隆/归档/取消归档、数据集创建与纯载荷（`csv_text` / `csv_base64`，禁止服务端路径）`step` CSV 上传、画布语义草稿命令、项目设备模型管理、地区财务 Profile 登记与绑定、财务覆盖/规划/计算配置保存、项目版本保存与恢复、冻结输入读取、确定性系统评估（`assess`）及规划解派生新版本（`apply-result`）；
  - 在 `/api/mcp` 接入受 `allow_task_submission` 服务端门控的 6 项计算与方案决策工具（`submit_task`、`cancel_task`、`retry_task`、`create_result_check_task`、`retry_task_evaluator`、`select_task_result`），完整遵守必填 `evaluation` 评价确认与快照冻结契约，并在冻结快照 `evaluation`、排队诊断及方案选定审计中显式记录渠道来源（`web_session` / `mcp_token` 与 `mcp_token_id`）；
  - 规范化 `provenance.conversion_note` 上传边界校验与默认溯源继承（原样保存合法自由文本，完整透传至克隆、ZIP 项目包与 `DataPage` 界面），并补齐 `report_series` 与 `transfers` 全部 `.xlsx` 导出工作表的纯文本单元格写入，确保含 `=`/`+`/`-`/`@` 前缀文本导出后不作为公式执行。
- **解决了什么问题**：打通外部 AI 客户端“从空白项目清洗导入数据 → 建模配置保存与校验 → 获授权提交真实计算 → 读取封存结果、触发评估与回填方案”的完整工程闭环，同时保持权限隔离、责任可追溯与表格导出安全。
- **版本进展到哪里**：`1.5.0-S2` 已交付，剩余 `1.5.0-S3`（制品静态校验与本地入库审批继承、官方方法论 Skill 包及 `1.5.0` 升版收口）按 [Roadmap](roadmap.md) 推进。

### 2026-12-03 — `1.5.0` 切片 1：MCP 专用多凭证、`SettingsPage` 管理与无状态只读发现协议

- **什么时候完成**：2026-12-03 完成 `1.5.0-S1` 开发与 Docker 前后端及 Playwright 真浏览器验收（产品版本暂保持 **`1.4.0`**，待 `1.5.0` 全部切片收口后统一升版）。
- **更新了什么**：
  - 在 `identity` 域新增 `mcp_tokens` 表与版本化迁移 `20261203_150_mcp_tokens`，支持多命名可撤销凭证（仅存 SHA-256 哈希、一次性明文、`30/90 天/永不过期` 与 `allow_task_submission` 授权标记），实现 `/api/mcp` 与常规 REST 双向凭证隔离及改密/停用自动失效；
  - 在个人“系统设置”页（`/settings`）新增“MCP 协同凭证”管理卡片，支持签发、一键复制 Streamable HTTP `mcpServers` 配置与单条即时撤销；
  - 在 `backend` 同进程挂载无状态 Streamable HTTP JSON-RPC 2.0 入口 `/api/mcp`，开放工程语义、公开契约、帮助文档、已启用设备与插件、地区财务 Profile、项目与已保存配置、数据集画像、全项目校验、任务与封存结果等只读发现工具及内置 `resources`/`prompts`。
- **解决了什么问题**：建立无需独立微服务或私有 SDK 的 MCP 安全接入与只读工程发现底座，外部 AI 客户端可按最小权限直接获取与工作台同源的语义、契约与校验诊断。
- **版本进展到哪里**：`1.5.0-S1` 已交付，后续按 [Roadmap](roadmap.md) 继续推进 `1.5.0-S2`（项目建模与计算闭环）与 `1.5.0-S3`（制品开发与官方 Skill 包）。

## `1.4.0` — 工程语义与数据画像

2026-12-03 完成 `1.4.0` 开发验收，进入小范围测试。

- 设备模型、插件参数与平台自有配置统一支持「精确定义 + 工程影响与选用 + 枚举选项说明」双层本地化工程语义（平台参数单一权威源经 `GET /api/deployment/semantics` 暴露）；界面字段标签与选项路径直接支持鼠标悬停、键盘聚焦或点击弹出浮层（不堆砌独立问号图标），设备编辑器支持在当前语种填写常用说明并无损保留全部语义。
- 官方双语设备模型与插件以新修订或版本交付，两份离线示范项目包使用新版计算插件。
- 数据管理统一使用设备数据与价格序列的标准 `step` CSV。旧无文件头的时间戳 CSV 需先转换。新版本支持记录来源与转换说明。
- 数据版本支持按量纲查看质量画像、按公历锚点查看月度分布，并在原分辨率下浏览峰值窗口和指定步区间。
- 对象与数组参数保留 JSON 类型并可查看子字段工程说明。数据上传会阻断不完整的重复周期和声明点数不符的文件。

## `1.3.0` — 2026-12-02 — 插件与设备平权及离线开箱

- 四个官方核心插件和 11 种基础设备迁入 Market，并随 Docker 镜像离线交付。仅初始化过官方插件的实例升级时，会为现有成员补齐设备目录并保留插件启用状态。参见 [部署手册](../developer-guide/zh-CN/deployment.md)。
- 项目包可携带当前计算配置。导入时按设备 ID 和插件版本列出缺少的依赖，成员可到定制中心安装并启用后重试。参见 [项目包契约](../developer-guide/zh-CN/formats/project-package.md)。
- 帮助中心提供两份离线园区示范包，分别演示热泵容量规划和光伏容量规划与财务评价。两份示范包都支持导入、轻量克隆和计算。参见 [离线示范项目](../user-guide/zh-CN/projects-and-access.md#离线示范项目)。
- 后端、任务运行器、市场投稿网关和帮助中心元数据已同步为 `1.3.0`。

## `1.2.0` — 2026-11-28 — 开放模型与算法插件生态（`E1–E5b`）与 `pIES Market`

从 `1.1.5` 或 `1.1.6` 升级前须先收口在途任务，再运行数据库迁移将可编辑计算配置升级为 13 字段并建立开放生态目录表。历史冻结快照与证据以只读方式保留。

### 2026-11-30 — `1.3.0` 切片 2：核心计算插件平权迁入、独立 SDK 退役与平台输入扁平标准化

- **什么时候完成**：2026-11-30 完成 `1.3.0` 切片 2（四大核心计算插件迁入 `market/artifacts/ies/`、内置阶段特权与独立插件 SDK 彻底退役、`backend` 冻结输入 `/work/in` 扁平标准化、纯命令行进程插件契约、首次冷启动离线装配及单向 `pIES-Market` 导出），经 Docker 后端/市场/网关/官方套件测试与真实冷启动验收（产品版本暂保持 **`1.2.0`**，待 `1.3.0` 全部切片完成后统一升版）。
- **更新了什么**：
  - **退役独立 SDK 与单源契约归口**：彻底删除独立 `sdk/` 目录及预设运行包装器；全仓公开契约 `.schema.json` 单一事实源归口至 `contracts/schemas/`；新增通用运行时镜像 `docker/Dockerfile.plugin-base`（`pies-plugin-base:latest`：`python:3.12-slim` + `numpy` + `highspy==1.7.2` + `pyyaml`，零 pIES 私有包，无预设 runner `ENTRYPOINT`）；插件清单 `runtime.entrypoint` 统一声明直接命令参数数组（读写 `PIES_WORK_IN` 默认 `/work/in` 与 `PIES_WORK_OUT` 默认 `/work/out`），`compatibility` 仅声明 `pies` 版本范围，独立投稿网关 `market_gateway/` 与全部 9 个官方核心/示例插件全面切换为零私有依赖实现。
  - **`backend` 承担完整 `/work/in` 扁平标准化与四大核心插件平权迁入**：`backend` 在冻结阶段直接输出已完成单位 SI/线性系数换算、方程 JSON AST 解析、拓扑/财务/时间轴扁平序列化、全周期数值 CSV 物化与 `/work/in/parameters.json` 注入的标准输入，并在退出后权威校验 `/work/out`；将 `ies.predictor.naive@1.0.0`、`ies.generator.highs_milp@1.0.0`、`ies.solver.highs@1.7.2` 与 `ies.evaluator.finance@1.0.0` 迁入 `market/artifacts/ies/`，`market/official_shared/` 不复制任何平台解析基础设施，仅保留官方生成器与财务评价器共用的纯财税/折旧/指标数学模块并按 `official_inject.yaml` 确定性注入，支持 `pies_market.export_official` 单向导出。
  - **彻底退役内置特权与首次冷启动离线装配**：删除根部 `plugins/`、`backend/solver-executables/`、`backend/iesplan/finance/` 冗余前向死代码及 `backend/iesplan/computation/generators/` 下 MILP 内嵌实现；移除 `pies-builtin-stages` 镜像/服务、`BuiltinStageCatalog`、`BUILTIN_*_SPEC`、静态默认阶段注册表、前后端 `source="builtin"` 分支与 `backend` 生产依赖中的 `highspy`；`backend/Dockerfile` 两阶段离线打包 `/app/official-suite/`，首次启动由 `bootstrap_official_suite` 经标准生态构建/断网自检通道自动安装并启用官方插件（`app_settings["official_suite_initialized"]` 单次保护确保停用/卸载后重启不复活）。
- **解决了什么问题**：彻底消除官方插件与第三方插件的特权差异及私有 Python SDK 语言绑定，明确 `backend` 负责平台输入扁平标准化与契约校验、插件纯进程消费标准扁平文件的清晰架构界面。
- **版本进展到哪里**：`1.3.0` 切片 2 已交付，后续按 [Roadmap](roadmap.md) 继续推进设备模型全量平权迁入（切片 3）与开箱体验收口。

### 2026-11-30 — 工作台轻量项目克隆（`1.3.0` Slice 4a）

- **什么时候完成**：2026-11-30 完成 `1.3.0` 切片 4a（工作台轻量项目克隆），经后端/前端 Docker 定向验证与 Playwright 真浏览器验收（产品版本保持 **`1.2.0`**，按切片逐步推进 `1.3.0`）。
- **更新了什么**：
  - **后端轻量克隆接口**：新增 `POST /api/projects/{project_id}/clone`（`201 Created`），支持可选 `name`/`description` 与服务端默认去重命名，单事务复制模型与拓扑、项目自定义模型、当前财务/规划/计算配置与当前数据集版本元数据；底层不可变对象直接共享 `StoredObject` 并独立挂载 `ObjectRef`，不复制历史任务、版本与结果证据；归档项目可由所有者克隆为 `active` 新项目。
  - **工作台与项目列表交互**：在项目列表行操作新增“克隆”按钮（支持“确认克隆”刷新列表或“克隆并打开”直达），在工作台顶栏新增“克隆项目”入口，同步复制本地画布节点布局，并补齐中英文 i18n 与正式文档。
- **解决了什么问题**：工程师在同一实例内派生对比方案时无需绕道完整的 `.zip` 项目包导出/导入，亦避免大时序 CSV 物理重复存储，同时保证克隆项目与原项目完全独立可编辑。
- **版本进展到哪里**：`1.3.0` 轻量项目克隆切片已完成，其余 `1.3.0` 切片按 [Roadmap](roadmap.md) 推进。

### 2026-11-30 — `1.3.0` 切片 1：插件清单能力声明、基础镜像与主财务契约解耦

- **什么时候完成**：2026-11-30 完成 `1.3.0` 切片 1（公共清单能力声明、基础镜像与三阶段网络隔离、主财务评价器契约解耦与显式 `perspective`），在 Docker 测试与前端验收通过后推进合入（产品版本暂保持 **`1.2.0`**，待 `1.3.0` 全部切片完成统一升版）。
- **更新了什么**：
  - **公开插件清单能力声明**：扩展 `plugin-1.0.0.schema.json` 清单模型，正式承载顶层 `capabilities`、`modes`、`precisions`、`outputs` 及 `composition`（含 `solvers`/`evaluators`/`companions` 等约束）；后端描述符、兼容性校验与基准对比门禁统一消费清单声明，不再按插件 ID 推断能力，并严格区分插件自身版本与契约版本。
  - **基础镜像与三阶段网络隔离**：在通用插件基础镜像 `pies-plugin-base:latest` 预装 `numpy` 与 `highspy==1.7.2`（不含任何 `iesplan` 领域代码）；在 `docker-compose.yml` 中接入一次性 `plugin_base` 服务随栈自动构建；在 `job_runner` 落实无 `requirements.txt` 插件镜像强制 `--network=none` 构建。
  - **主财务评价契约解耦与显式 `perspective`**：移除写结果、评价器单点重试与 Excel 导出对 `"ies.evaluator.finance@1.0.0"` 的硬编码，改按 `produces` 包含 `"ies.financial-evaluation@1.0.0"` 识别并约束单次任务最多启用 1 个主财务评价器（通用 `ies.evaluation-report@1.0.0` 不限）；在 `ies.financial-evaluation@1.0.0` 契约、Excel 财务摘要与前端结果页增加显式 `perspective` / `perspective_description` 展示。
- **解决了什么问题**：
  - 消除核心代码对特定插件 ID、硬编码能力表及单一“项目投资”视角的隐式绑定，为后续移除内置默认计算链与接入第三方财务/求解插件扫清契约障碍，同时简化开发与部署期基础镜像构建流程。
- **版本进展到哪里**：`1.3.0` 切片 1 已交付，后续按 [Roadmap](roadmap.md) 继续推进内置插件迁出、预装默认生态包与开箱引导。

### 2026-11-29 — 工程科研定位与适度防御架构收口（`ADR-0018` / `C1–C8`）

- **什么时候完成**：2026-11-29 完成依据 `ADR-0018` 与架构宪法（`1.24.1`）规划的阶段二全仓收口（`C1–C8`），在 Docker CI、Ruff 与前后端回归验证后合入主线（产品版本保持 **`1.2.0`**）。
- **更新了什么**：
  - **单活动版本制品与模板生命周期（`C1`）**：移除插件/设备模型与模型模板发布中的 `expected_version` CAS、`stale_image_ref`/多接口重试清理状态、`409 ECO-UNINSTALL-IN-USE` 两步阻塞、重复本地 `expected_sha256`/同版本字节比对、`claim_template_publish` 三次幂等查重及冗余草稿 Blob 写入，保留单一活动版本与 `delete_plugin_image` best-effort 清理。
  - **边界单点校验收敛（`C2`、`C6`）**：将 `market/pies_market/device_validate.py` 收缩为 Schema 结构与必填字段检查；安全 YAML 解析统一基于 `PyYAML` 并移除镜像式财务子表逐格复验及本地冗余文件系统拦截；`ResultAdapter` 保留极简 `spawn` 子进程还原并去除 `RLIMIT_AS` 探针与多级临时物化；移除正向财务仿射区间与跨边界重复校验、求解器未加速路径纯 Python LP 复验（保留 `on_demand_mutex` 松弛内部核查），并清理提交期 CSV 全量回读、读库重验及 `api/wrapper_keys.py`、`computation/registry.py` 等零调用死代码。
  - **单控制面调度与 `TaskAttempt` 收敛（`C3`）**：移除 `ControlPlaneDetached` 热重启接管、`task_leases`/`unlock_task_case`、双后端队列、`compute_slots` 锁表及多层回退状态机，收敛为单进程调度器 + `TaskAttempt` 唯一所有权，保留正常计算与多评价器并行、评价器单点重试及 `only_if_latest_owner_task_id` 索引保护。
  - **`job_runner` 与本地存储简化（`C4`）**：移除流 socket 强杀、宿主机 cgroup/挂载自省与过度容器参数（`--read-only`/`cap_drop`/`pids_limit`/`tmpfs`），保留 `--network=none`、CPU/内存限额、`/work/in:ro` 与超时/取消强停；存储收敛为标准本地目录 + `os.link` + `EXDEV` 单一复制兜底与 `ObjectRef` 孤儿清理，移除 `reconcile`、`ref_count` 缓存修复与废弃 `[solver]` 白名单。
  - **投稿网关与远端市场瘦身（`C5`）**：移除 `market_gateway/` 内存滑动窗口限流、请求体限制中间件、全包 `'@'`/邮箱正则扫描与 3 阶段 GitHub 分支树对账，保留 Token 保护、HMAC 发布者邮箱绑定、简单 OTP 冷却、ZipSlip 路径/总量上限及远端市场 `index.json` 单次 `sha256` 校验。
  - **单主前后端、静态帮助中心与无启动触发器不可变约束（`C7`）**：移除单主项目 `expected_revision` 乐观锁/409 横幅/`WorkspaceCoord` 并发队列、`sessionActivity` 心跳、未启用 OIDC/PKCE、`auth_events` 与日常审计；帮助中心直接通过 React JSX 安全渲染构建期静态 `manual/` Markdown（禁用 `dangerouslySetInnerHTML`，不做多余消毒流水线）；取消 8 领域启动期 PostgreSQL 不可变触发器与 `pg_advisory_xact_lock`，改由 append-only Repository 接口与数据库唯一/外键约束保障。
  - **CI 精简与旧测试清扫（`C8`）**：移除 `pg_concurrency` CI 任务与探测脚本、将 `cold_start` 3 轮矩阵收敛为单轮验证、`select_tests.py --self-test` 仅在选择器变更时运行，并清扫过时防御性测试及选择器失效路径、同步双语更新日志。
- **解决了什么问题**：
  - 消除面向大型互联网/高并发系统的过度防御状态、重复校验与死代码，在不削弱正常计算并行、容器断网隔离、外部输入边界、基础会话权限与结果追溯的前提下，大幅降低控制面、市场与 CI 的维护与运行开销。
- **版本进展到哪里**：`1.2.0` 架构收口（`ADR-0018` `C1–C8`）全部完成并验证通过；下一里程碑按 [Roadmap](roadmap.md) 推进 **`1.3.0`**（插件与设备彻底平权及开箱体验）。

### 2026-11-28 — 开放模型与算法插件生态、静态公共市场与工程参考件（`E1–E5b`）全量交付

- **什么时候完成**：2026-11-28 完成 `P1` 阶段全部六个切片（`E1`、`E2`、`E3`、`E4`、`E5a`、`E5b`），并通过全量 Docker CI 与独立 Herdr Codex 审查合入主线，产品版本由 `1.1.6` 正式升级至 **`1.2.0`**。
- **更新了什么**：
  - **公共市场索引与归档契约（`E1`）**：定稿 `ies.market-index@1.0.0`、`ies.market-submission@1.0.0` 公共索引与投稿契约，并建立插件离线静态契约校验与确定性归档打包规则。
  - **本地生态治理、Plan B 单活动版本与受控构建（`E2`）**：交付本地制品与插件镜像（`pies-plugin/*`）生命周期管理；**严格采用单活动版本策略（Plan B，不提供同 ID 多版本切换或历史任务版本钉死，不引入跨版本迁移层）**；非依赖插件强制 `--network=none` 构建与自检，设 `pip_index_url` 时仅传单一 `--index-url` 防止依赖混淆；采用事务行锁防在途竞态，在途任务使用中返回 `409 ECO-UNINSTALL-IN-USE`；规范 `user.<ns>.*` 本地草稿与 `<publisher>.*` 市场命名空间及外部入口三分 SHA-256 核验边界。
  - **独立静态公共市场仓库（`E3`）**：交付可独立部署的 `ThermalEng/pIES-Market` 纯静态市场仓库与 `--network=none` 只读 PR 自检 CI，构建生成权威 `index.json` 与同源免登录静态浏览/下载页（远端下架不影响本地已安装实例）。
  - **极薄无状态隐私投稿网关（`E4`）**：交付 `market_gateway/`（SMTP 邮箱验证码 + HMAC 挑战凭证 → 短期无状态投稿凭证 → 基于市场 `MARKET_HMAC_SECRET` 的 `publishers.yaml` 邮箱摘要核对 → 幂等创建 GitHub PR），全程零明文邮箱落库或日志记录。
  - **统一前端市场、动态编排、通用评价报告与后端接通（`E5a`）**：
    - 升级 `/custom` 为“模型与算法”双页签（默认保留「我的创作/草稿」以兼容既有用例，支持常用字段与 `.device.yaml` 五类标准端口 `in`/`out`/`bidirectional`/`predefined`/`blind` 双向同步及本地导入导出；「市场与已安装」提供三态目录、版本折叠、未就绪状态护栏及联网模式 OTP 投稿向导）；
    - 新增管理员 `/admin/ecosystem` 页（正交配置 `market_mode` × `local_upload_requires_approval`、单源 URL、待审批队列与在途保护镜像清理）；
    - 升级“计算配置”页消费 `/api/ecosystem/stage-catalog`，按 `parameters_schema` 动态生成槽位表单并装配符合 13 字段契约的 `{target: {instance, interface}, algorithm, parameters}` 预测项与并联 `evaluators[]`；
    - 升级“结果分析”页通用渲染 `EvaluationReportView`（`summary`、`metrics`、`line`/`bar`/`area`/`scatter` 图表、`tables`）与失败评价器单点重试，并在 Excel 导出中为非财务自描述评价报告增设独立清洗且 `<=31` 字符的工作表（原有官方财务工作表保持不变）。
  - **精选工程参考件与 1.2.0 正式发布（`E5b`）**：
    - 交付 **4 个参考设备模型**（`ies.device.chp` 燃气热电联产、`ies.device.thermal_storage` 蓄热/蓄冷水罐、`ies.device.absorption_chiller` 吸收式制冷机、`ies.device.wind_turbine` 风电机组）与 **4 个可替换参考 Python 插件**（`ies.predictor.seasonal_joint` 多目标联合季节预测、`ies.solver.highspy_ref` 带 `requirements.txt` `highspy==1.7.2` 的外部 `.mps` 求解器、`ies.algorithm.economic_dispatch` 带 `iterations.jsonl` 迭代输出的一体化经济调度、`ies.evaluator.carbon_reliability` 自描述碳排放与可靠性评价器）；
    - 统一提升 `backend`、`job_runner` 与帮助中心元数据至 `1.2.0`，并同步全部中英文开发者/使用者文档、变更日志与升级手册。
- **解决了什么问题**：
  - 彻底打通第三方设备模型与算法插件从本地开发、离线审批或公开市场拉取、安全断网构建自检，到配置编排、并行评价渲染、Excel 导出及合规镜像清理的全链路，并以 Plan B 单活动版本设计保持核心域简洁可审计。
  - **从 `1.1.5` / `1.1.6` 升级提示**：先排空或收口全部 `queued` / `running` / `cancelling` 在途任务，执行 `v1_2_0_calc_config`（如自 `1.1.5` 升级）与 `20261127_120_ecosystem` 数据库迁移，再运行 `docker compose up -d --build` 重建核心容器栈，并按需启用可选的 `market/` 与 `market_gateway/`；历史 `CalcSnapshot` 与 `Evidence` 原样只读保留。
- **版本进展到哪里**：`1.2.0`（`P0 F1–F4/G0` 与 `P1 E1–E5b`）已全部交付并完成端到端验收；下一里程碑按 [Roadmap](roadmap.md) 推进 **`1.3.0`**（规划—运行闭环与场景分析）。

## `1.1.6` — 2026-11-27 — `1.2.0` 计算底座重构（`F1–F4`）与 `G0` 门禁收口

### 2026-11-27 — 计算底座单向流水线、受限子进程还原与并联可重试评价（`F1–F4` / `G0`）交付

- **什么时候完成**：2026-11-27 完成 `P0` 阶段 `F1–F4` 四个切片及 `G0` 收口修复（PR `#81`–`#86`），并通过全量 Docker CI 与 Herdr Codex 独立审查合入 `master`，产品版本由 `1.1.5` 升级至 **`1.1.6`**。
- **更新了什么**：
  - **核心计算契约（`F1`）**：定稿 13 字段 `CalculationConfig`（移除 `convergence`，引入分槽 `options` 与并联 `evaluators[]`）、与特定求解器/适配器解绑的 `SolverBundle`、插件 `consumes`/`produces` 清单契约，以及标准原变量解（`ies.primal-solution@1.0.0`）、标准工程解（`ies.engineering-solution@1.0.0`）与自描述评价报告（`ies.evaluation-report@1.0.0`）Schema。
  - **HiGHS 质量内聚与受限 `spawn` 子进程还原（`F2`）**：将原模型容差核查与连续需量上包络紧度检查全部收归 HiGHS 求解器内部；移除旧 `ResultAdapterRegistry` 与 `evaluator_highs`，在 `backend` 建立通用可信 `ResultAdapter`，通过零拷贝输入复用（直接路径/`os.link`/跨盘只读 symlink）与受限 `spawn` 子进程还原工程解及步序列投影、退出即由内核释放内存。
  - **同源正向财务评价与独立基准核验（`F3` / `G0`）**：交付独立正向财务评价插件 `ies.evaluator.finance@1.0.0`，并在测试库固化 6 份 `1.1.5` 提交 `b490989e` 导出的冻结黄金 JSON 基线，完成跨版本数值等价核验。
  - **单向流水线、并联评价、独立重试与迁移（`F4` / `G0`）**：切换单趟单向流水线与 `os.link` 硬链接交接；按 `predictor` 插件同层分组联合预测；支持一体化 `Algorithm` 直出同构 `solution.json`；落地 `0..N` 评价器并联隔离（默认 `[stage].evaluator_max_concurrency = 1`，部署可调）与单评价器 `analysis` 子任务独立重试（保持原已 `completed` 任务与更新核心任务的 `ResultIndex.is_latest` 顺序不被倒拨）；完成 `1.1.5 → 1.2.0` 一次性数据库迁移（[v1_2_0_calc_config.py](../../backend/iesplan/migrations/v1_2_0_calc_config.py)）及历史冻结 `CalcSnapshot`/`Evidence` 只读保护。
- **解决了什么问题**：
  - 彻底清除跨容器外循环与旧 14 字段/HiGHS 专属评价耦合，实现求解器（如第三方 `.mps` `Solver`）、一体化算法与多评价器的插件化可替换，隔离单个评价器异常、支持局部失败后不重跑主求解的单独重试，并消除长周期大工程解还原对控制面进程的内存放大风险。
  - **从 `1.1.5` 升级提示**：请使用 `docker compose up -d --build` 重新构建 `backend`、`job_runner` 与 `web`；运行数据库迁移前，[v1_2_0_calc_config.py](../../backend/iesplan/migrations/v1_2_0_calc_config.py) 会自动拦截并要求先收口所有 `queued`/`running`/`cancelling` 未终结任务，随后按原意图保留或映射评价器配置并原样保留历史冻结快照与证据。
- **版本进展到哪里**：`1.1.6` 已完成 `P0` 计算底座重构并通过全部 `12/12` `G0` 强制门禁；下一阶段按 [Roadmap](roadmap.md) 启动 `P1`（`E1–E5` 开放生态与 `pIES-Market`），交付后将发布 **`1.2.0`**。

## `1.1.5` — 2026-11-25 — 临时计算容器流水线、统一插件契约与后端资源调度收敛

### 2026-11-25 — `1.1.5` 临时计算容器架构与调度收敛（S1–S4）交付

- **什么时候完成**：2026-11-25 完成 S1–S4 全切片交付，并将产品版本由 `1.1.0` 升级至 **`1.1.5`**。
- **更新了什么**：
  - **容器代理 `job_runner` 与断网临时计算容器**：新增极薄容器编排代理 `job_runner`（`job_runner/pies_job_runner`），仅暴露 5 个固定业务操作（`build_plugin`、`start_stage`、`inspect_stage`、`stop_stage`、`cleanup_stage`），负责构建镜像并以 `--network=none`、非 root 身份拉起一次性计算容器；内建按宿主机可用逻辑核数自动钳位 `cpu_cores`（Host NCPU Clamping）及 `/readyz` 就绪检查。
  - **统一计算阶段插件契约**：确立 `ies.algorithm-plugin@1.0.0`（`plugin.yaml` + `/work/in` → `/work/out`）统一阶段契约，覆盖 `predictor`、`generator`、`solver`、`evaluator` 与一体化 `algorithm`。
  - **阶段容器镜像与零拷贝交接**：生成器阶段直接从 `/work/in` 消费冻结序列输入并采用 `os.link` 硬链接零拷贝跨阶段交接文件。
  - **14 字段 `CalculationConfig`**：统一 `ies.calculation-config@1.0.0` 的 14 个必需顶层字段，同时支持分步组合（`generator` + `solver` + `evaluator`）与一体化算法（`algorithm`）配置。
  - **`backend` 嵌入式调度器与服务收敛**：`EmbeddedScheduler` 收敛进 `backend` 进程（隔离 `compute_slots`、`io_slots` 与 `build_slots` 有界线程池），正式退役常驻 `io_worker` 与 `compute_worker` 守护进程（移除 `backend/iesplan/worker/main.py`），常驻部署收敛为 **5 个容器**（`postgres`、`redis`、`job_runner`、`backend`、`web`）。
- **解决了什么问题**：
  - 彻底将 `backend` 与重计算/第三方插件执行环境物理隔离（无 Docker Socket 直挂、无数据库或对象存储凭证、无出网权限），避免计算内存峰值或异常拖垮控制面，同时消除独立常驻 Worker 的冗余运维与跨阶段重复序列化拷贝开销。
  - **从 `1.1.0` 升级提示**：因 `io_worker` 与 `compute_worker` 已从 `docker-compose.yml` 移除，升级时请执行 `docker compose up -d --build --remove-orphans`（或先执行 `docker compose down --remove-orphans` 再启动）以清理旧的孤立 Worker 容器。
- **版本进展到哪里**：`1.1.5`（S1–S4）已全部验收并合入 `master`，下一里程碑按 [Roadmap](roadmap.md) 推进 **`1.2.0`**（开放模型与算法插件生态与 `pIES Market`）。

## `1.1.0` — 2026-11-24 — 求解器内建结构加速与大规模长周期求解优化

### 2026-11-24 — `1.1.0` 求解器内建结构加速（S1–S3）交付与收口

- **什么时候完成**：2026-11-24 完成 S1 加速契约与护栏、S2 按需互斥恢复与大 LP IPM/Simplex 精修、S3 同预算防 OOM 对照验收，以及 `kNotset` 不可行状态保真与任务中心挂载同步竞态修复，正式将产品版本提升至 **`1.1.0`**。
- **更新了什么**：
  - `ies.generator.highs_milp@1.0.0` 默认开启 `acceleration.mode="on_demand_mutex"`（兼容旧冻结配置缺省或显式关闭），在 Bundle 内导出纯结构互斥元数据 `input/acceleration.json`，不新增独立前置缩域插件层。
  - `ies-highs-solver`（`ies.solver.highs@1.7.2`）实现同句柄按需互斥松弛与多轮恢复：先求解连续松弛，达到列数阈值（`>= 10,000` 列）时切换 IPM 求解并使用缩放感知容差核查原模型完整约束；必要时通过 `clearSolver()` + Simplex 精修或按需加回双正冲突行；若出现合法松弛无界或原模型核查失败，安全回退原 MILP 且绝不发布未核查或伪造的原变量解。
  - 统一预算与状态诚实性护栏：严格以 `deadline` 与 `io_margin` 控制轮次与写盘余量，已通过原模型核查的最优可行解先原子落盘再继续后续阶段；修复 HiGHS 1.7.2 在无解后重置 `solver="choose"` 导致 `model_status` 退化为 `kNotset` 的缺陷，先读取状态与解数据再恢复求解器选项。
  - 同步修复前端任务中心重挂返回时 `refreshDetailed()` 未落定即提前水合并开放「提交任务」弹窗的竞态问题，防止过期草稿快照覆盖在途编辑。
- **解决了什么问题**：
  - 显著压降大规模长周期 MILP 算例的根节点割平面内存膨胀与超时风险：在 `8 GiB` 零 Swap 隔离对比基准中，`campus_5y_bat_zero` 由基线 `OOMKill`（`8,192 MiB` 触顶）转为 **`11.84s`** 精确最优（`Gap=0.0%`，峰值 RSS 下降 `85.4%`）；`campus_2y_budget1`（`60s` 预算）由基线 `121.12s` 超时无解转为 **`49.69s`** 精确最优；`campus_10y_bat_on`（`120s` 预算）消除 `+505s` 过冲并稳定收口在 `120.40s`。
  - 保留完整物理守恒、分月电价、自然月需量与税后现金流数学口径，兼容历史冻结快照与 `acceleration.mode="off"` 回退路径。
- **版本进展到哪里**：`1.1.0` 求解器结构加速主线全部完成并合入 `master`，下一里程碑按 [Roadmap](roadmap.md) 进入 **`1.2.0`**（模型与算法、Provider SDK 与设备扩展）。

## `1.0.0` — 2026-11-22 — 正式打包发布与全流程工程测试收口

### 2026-11-22 — `1.0.0` 正式打包发布

- 统一将唯一产品版本源 `backend/pyproject.toml`（以及 API 运行时 `__version__`、导出器版本与帮助中心构建清单）升级为 **`1.0.0`**，标志着完成全部工程测试验证的小范围正式版打包对外发布。
- 依据大规模长周期算例实测中传统分支定界 MILP 求解器耗时过长的观测结论，在 [Roadmap](roadmap.md) 的 `1.0.0` 之后正式插入 `1.1.0` 专项任务——**非传统求解器与大规模长周期求解加速**，其余 `1.x` 规划依次顺延为 `1.2.0`～`1.7.0`。
- 以下汇总随 `1.0.0` 一并交付的 `0.2.0`～`1.0.0` 已实现变更记录：

### 2026-11-22 — 结果分析页签分层与过程图表可视化

- 结果分析页面重构为五个功能页签（总览、财务与现金流、过程与税务、工程与曲线、评估与导出），并将 URL `?tab` / `?detail` 状态持久化用于可恢复导航与返回。
- 过程数据与长序列（逐年现金流、运营年度分量、自然月需量、月度增值税、所得税与折旧、命名成本/金额及资产账面值）在一级页面默认采用原生 SVG 图表展示，支持图例开关与悬停/聚焦精确查看原始封存字串。
- 新增二级明细页与统一分页筛选表格，支持按计量绑定、抵扣池、规则、期间轴与关键字筛选及逐页浏览，计算步序列同步提供步序列原始数据表与评估历史分页。

### 2026-11-21 — 会话历史与 Worker 断连恢复修正

- 会话到期清理只更新活动会话，保留已撤销和已过期会话的历史。
- Worker 在发布检查点前探测数据库。断连期间按退避节奏等待并记录告警，恢复后写入产物并继续收拢任务。

### 2026-11-21 — 画布和登录按实际网络请求工作

- 浏览器的离线标志不再阻挡画布操作。刷新、自动保存和登录都按实际请求结果反馈。

### 2026-11-21 — 会话、管理操作与导出契约简化

- 同一账号可同时使用多个会话，新的密码至少 6 位。改密与停用统一失效旧会话。
- 项目删除使用普通确认。管理员删除账号前可看受影响项目，解锁任务直接撤销旧尝试并重新排队。
- Excel 与项目包按项目权限和导出对象 ID 下载。Cookie 继续使用 HttpOnly 与 SameSite=Lax，跨域由 CORS 配置管理。

### 2026-11-21 — 存储状态、上传与孤儿清理简化

- 任务直接尝试持久化，按实际存储错误报告失败。健康与存储状态读取容量、引用和对象元数据。
- 管理员可预览或直接清理无引用的对象。移除回收站、上传配额和上传元数据键白名单，保留文件大小、CSV 领域规则和 ZIP 路径校验。
- 移除未接入生产的旧证据提交入口和重复的数据库授权语句。Worker 的证据提交继续使用尝试 token，数据库继续通过触发器约束不可变记录。

### 2026-11-21 — Worker 尝试与内置求解启动简化

- 活动任务在短时休眠、断网或数据库断连后保留执行资格。任务进程异常退出由监督进程收拢，整机退出留下的任务由管理员解锁。
- 内置 HiGHS 在计算 Worker 启动时检查版本并自检。任务执行按块交接声明输出，表达式由 AST 白名单检查，支持 grid_import 等正常变量名。

### 2026-11-20 — 冻结基准提交复用证据查询投影

- 引用已有任务结果时，从指定证据的查询投影读取封存财务评价；没有索引时沿用流式投影。修复大型证据全量读取使提交失败的问题，保持原权限、证据身份和差额评价口径不变。既有证据与快照不需要重算或改写。

### 2026-11-19 — 释放求解前的构模临时对象

- 边界分析的协作停止回调不再持有整个构模器；构模完成、取消或失败时释放税务迭代器；参数流结束后释放表达式索引。分块生成包保持原内容和生命周期，调整不影响调度模型、结果口径或检查点恢复协议。
- Docker 回归在禁用循环 GC 时验证无税、增值税、所得税及两税并用四种形态均及时释放构模器，生成包仍可流式读取。25 年真实案例的求解期资源用量由独立验收复核。

### 2026-11-15 — 求解器内部时限与外层进程监督预算衔接

- `ies.generator.highs_milp@1.0.0` 将外层进程监督宽限 `PROCESS_IO_GRACE_SECONDS` 由 60 秒调整为 600 秒（`command.timeout_seconds = time_limit_seconds + 600`），仍原样将用户请求的 `time_limit_seconds` 传入 HiGHS 内部 `--time_limit`，不扣除读模耗时，也不为迎合部署硬上限而静默缩短求解时长；完整进程预算继续由既有 `DeploymentPolicy.max_timeout_seconds` 在启动前校验，超限时启动前拒绝、不裁剪预算。该 600 秒有界宽限用于进程启动、`readModel`（独立读模诊断约 88～93 秒；此前日志中的 177 秒属 presolve 而非读模，且保留日志未出现整数可行解）、正常收尾、解内容生成与文件写出，属于有限预算，更慢输入仍可能触发真实外层超时。
- 受信任可执行文件 `ies-highs-solver` 通过 `stderr` 使用单调时钟分别记录 `read_model`、`run` 与 `solution_write` 的起止事件、状态和耗时，沿用现有 stdout/stderr 采集链路定位中断阶段，不新增独立监控服务或由 Worker/运行时解析求解日志控制时限；保持原有 `kTimeLimit`（有可行解正常退出 `feasible`、无可行解正常退出 `not_solved`）、外层超时/取消/租约隔离（不凭残留解文件升级为成功）及输入读取/`kError`/写出失败非零退出语义不变，无新增配置字段或协议版本。
- Docker 后端定向回归分批 371 项通过（覆盖预算生成与确定性、`max_timeout_seconds` 启动前边界、延迟读写耗时、真实 HiGHS 原生时限含/无可行解、外层强杀/取消/租约隔离、阶段计时日志、计算链、Worker/任务 API 及架构门禁），变更文件 Ruff、`help_markdown` 逻辑测试及 CI 测试选择自检通过；本次未修改前端界面或重启既有工程验收栈，不宣称 `0.15.0` 整体验收完成。

### 2026-11-15 — 月度需量连续上包络紧度检查与对照收口

- 生成器启用连续需量上包络时，在 `input/parameters.jsonl` 记录月峰与同月流量变量的实际求解列位置（未启用上包络不输出）；HiGHS 结果适配器在发布 `kTimeLimit` 或 `kOptimal` 解前核对 `peak - max(flow[t]) <= tol`，发现峰值虚高时拒绝发布失真账单、税额与现金流，并分别映射为 `not_solved`（时限原模型无可行解）与 `numeric_failure`（最优容差停机未压紧），`results.rules.check_optimality`、前端 `SolverSummary` 与中英文求解状态文案同步支持 `numeric_failure`。
- 修复 PR #75 遗留的非最优候选虚高需量峰漏洞，并补齐独立/全零/混合零费率真实求解、`margin < 0` 反例、`assets` / `net_cashflows` / 多种税额度量与嵌套派生税、禁用约束、滞后派生税跨闰年折现手算对照、同模型认证与精确计量点隔离及真实 HiGHS 虚高分支拦截测试。
- Docker 后端定向回归在最终代码状态分批通过 211 项（`test_demand_envelope.py` 25 项、`test_issue04_d2.py` 14 项、`test_highs_milp_provider.py` 11 项及适配器/参数流/结果接口/架构门禁等 161 项，含 31 项架构门禁），前端 26 个逻辑测试文件、构建与帮助清单生成通过，隔离 Docker Playwright Chromium 定向 15 项（`infra`、`result-planning-solution`、`tax-chain`、`admin-help-lang`）通过，Ruff 与 CI 选择器自检通过。不掩盖精确分支在窄区间 `2**k` 缩放下的既有限制，未修改既有快照、任务或验收部署，不宣称 `0.15.0` 整体验收完成。

### 2026-11-10 — 近零现金流 IRR 与回收期状态修正

- IRR 和回收期统一使用绝对金额及相对尺度判零，避免将求解浮点残差解释为有效收益率；全零或仅有近零残差的现金流返回无值及退化状态。原始现金流、逐年金额和 NPV 保持原精度，不改写历史封存事实。
- 回收期不再将无实质资金缺口误报为 0 年，新增 `not_applicable`（不适用），与投资后未回收分开；延后投资和换新沿原始年轴评价。中英文结果卡片、类型、Excel 状态消费及使用者／开发者手册同步。
- Docker 后端 184 个用例分批通过（含 6 项端到端现金流求解链）；真实 Chromium 3 个财务场景通过，覆盖零现金流、正常可回收、未回收、历史任务不漂移及 Excel 内容；前端 26 个逻辑测试文件、生产构建通过。本项不开发 IRR 最大化，也不修改求解目标或现有验收部署。

### 2026-11-10 — 月度需量峰值的等价连续上包络

- 最大化税后 NPV 且完整财务依赖满足严格单调条件时，月峰值只保留连续上包络，不再生成峰值时刻选择位及其上界选择行；认证涵盖共同计量点的全部费项、进项抵扣、VAT 实缴附加税和所得税盾，不以正费率单独判定。
- 零权重或非 NPV 目标、退款领取条件、实际消费的金额／资产／现金事项和反向金额约束等未认证用途，继续使用精确最大值编码。物理调度、有限界、自然月、税务、来源与同次解结果语义不变；不增加设备／案例／求解器特例，不修改既有快照、模型、任务或验收部署。
- Docker 定向回归 241 项分批通过，其中新增 16 项对照与边界用例，覆盖小时／半小时真实求解、两种含税口径、附加税、跨年留抵与亏损、非零折现率、共享峰值和实际金额依赖；同时回归需量、NPV、税务、金额约束及编译器边界。不以小模型结果替代全周期工程验收，也不承诺固定提速倍数。

### 2026-11-10 — 模型上下界属性引用保存与读取修复

- 接口与内部变量的 `valid_range.minimum/maximum` 在规范保存、最终设备 ID 分配和读取时保留 `{property_ref: ...}`；数值界、无界、缺省值域和状态初值语义不变。不增加契约版本、设备特例、运行期热加载或重复校验。
- 保存后仍由实例参数或规划决策量约束实际能力。Docker 后端定向回归 272 项及 Ruff 通过，覆盖直接 YAML 与模板保存、不可变快照、零功率互斥消除、非零功率限幅及规划功率关系；真实 Chromium 2 项通过，验证模型保存、选择器、拖放、参数、连线、冻结、求解和结果消费，前端生产构建通过。
- 已丢失引用的历史对象不原地修改，须从正确原始模型形成新的不可变内容并显式采用；本项未修改既有工程测试环境、历史版本、快照、任务或结果，也未启动工程长计算，不宣称 `0.15.0` 整体验收完成。

### 2026-11-10 — 会话按用户无操作期限过期

- 默认 8 小时改为空闲期限，不再登录满 8 小时即强制退出。可见页面的真实指针、键盘编辑和滚动触发续期，未提交的表单操作同样有效；密集操作按 30 秒合并，没有新操作不保活，后台轮询、自动刷新和隐藏／休眠后的陈旧活动不续期。
- 续期同步延长服务端会话和同一 HttpOnly Cookie，保留 HTTPS 的 Secure 及 SameSite 属性；过期点即失效，过期或撤销的会话需要重新登录。改密、退出及后台任务各自按原有规则推进。续期网络错误可见，后续真实操作可重试。
- Docker 后端认证／CSRF／架构回归 75 项、前端逻辑 26/26 文件、生产构建及真实 Chromium 认证回归 4 项通过。时间推进测试验证操作续期能跨越原登录期限，只读访问不续期且到期拒绝恢复；浏览器验证 Cookie 同步、未提交编辑续期及首次角色读取断网后仍可续期。本次未部署或操作既有工程测试栈与计算任务，不宣称 `0.15.0` 整体验收完成。

### 2026-11-09 — 曲线读取限流与切页取消

- 结果页先展示摘要、财务和规划解，曲线按序列及分页依次读取，保留所有序列、身份、单位和原始值；切页、切换任务、重试或翻页会取消旧请求，迟到响应不覆盖新选择，主动取消不冒充读取失败。
- 逐时查询在完成权限、归属及对象定位后，由顶层只读用例归还数据库连接，再扫描封存文件；不扩连接池，不改求解、任务或结果封存协议。已取消的外部请求信号也正确传递到 HTTP 层。
- Docker 后端结果／认证／架构邻接回归 109 项、前端逻辑 25/25 文件、生产构建及隔离 Chromium 曲线回归 4 项通过。单连接池测试证明文件扫描期间其他查询仍可取得连接；浏览器实测慢曲线切到任务中心、版本历史后重入可完整恢复。未操作已有工程测试栈或在途任务，不据此宣称 `0.15.0` 整体验收完成。

### 2026-11-09 — 工作台项目标题去重

- 移除侧栏重复的项目名和无业务含义的“IES”装饰占位，项目名称仅在内容区顶部显示，保留当前版本、币种与自动保存状态；删除对应的桌面和窄屏闲置样式。
- Docker真实Chromium先在旧界面复现同名标题出现两次，再验证七个子页面始终只有一个项目标题，以及中英文、深浅色和窄屏展示；相关浏览器回归3项、前端逻辑24个测试文件与生产构建通过。未调整后端、原测试部署、任务或计算结果。

### 2026-11-09 — 任务完成进度与运行状态反馈

- 任务完成后，列表和详情统一显示100%／完成阶段，不再被最后一次85%等阶段上报覆盖；保留历史阶段观测和资源详情，失败、超时和取消仍显示停止处进度。运行中状态的缺口圆使用已有旋转动画，完成后停止，遵从减少动态效果偏好。
- 明确多任务并行由可用Worker数与全局计算槽位共同决定；长计算验收的串行纪律不属于业务限制，本次不调整既有部署并发。Docker后端80项、前端逻辑24个文件及真实Chromium任务运行／完成回归通过，前端生产构建通过；未重启既有工程测试环境，不宣称`0.15.0`整体验收完成。

### 2026-11-09 — 会话到期跳转与 HTTP 错误展示

- Cookie 到期后，受保护请求返回“需要登录”时统一清除前端会话标记并跳转登录页，JSON 和下载请求一致；保留登录失败、待接管会话及其他授权失败各自的处理。代理返回 HTML 错误页时显示实际 HTTP 失败，不再误报为成功数据格式错误。
- 明确默认 8 小时固定会话与 60／120 秒请求等待时间的区别，已提交任务不因退出登录而取消。Docker 前端构建、24 个逻辑测试文件及真实 Chromium 的 Cookie 到期后当前页／刷新跳转、登录／接管、HTTP 错误和 Excel 导出回归通过；未改动会话有效期或增加自动续期。

### 2026-11-09 — 大结果按需读取与流式报表

- 完整证据继续不可变封存；发布结果时同事务建立轻量查询索引，结果展示、评价、选用和应用只读取所需的封存事实。既有证据可以通过显式索引命令建立同样的查询入口，无需重新求解；未建立索引时按流式投影读取，不在查询中写入数据。
- 逐步曲线以最多 1,000 个原始点的窗口展示，支持前后翻页和按原始计算步跳转，保留全部序列身份、单位及全量点数；Excel 使用流式工作表和磁盘分块转置导出全部数据，项目包仍包含完整证据。
- Docker 定向后端回归及隔离 Chromium 的曲线窗口、规划解和 Excel 回归通过；1.5 GiB 合成 JSON 在 1 GiB、无 Swap 容器中完成投影，进程峰值 RSS 约 25 MiB。未修改既有工程测试环境、未重跑长求解，不宣称 `0.15.0` 整体验收完成。

### 2026-11-08 — 可记忆的深色模式

- 语言与外观统一使用浏览器本地偏好读写，分别保存，页面首次渲染前恢复；中英文切换立即更新文案、数值格式化语言及页面语言标记。首次默认中文、浅色，不绑定账号或项目。Docker逻辑测试23/23文件及语言／主题／帮助Chromium回归9/9通过，真实关闭重开浏览器验证英文＋深色及中文＋浅色均保留。
- 浏览器重启用例的临时档案移至容器临时目录并在结束后清理，避免Chromium私有目录权限阻断CI证据上传；非root用户可遍历全部测试证据目录，目录中不再含浏览器档案。
- 登录页与应用顶栏在语言按钮旁提供一键浅色／深色切换，支持键盘操作及状态读出。选择保存在当前浏览器，刷新、退出登录及关闭浏览器后再次打开均保留，与语言和项目数据独立；首次打开保持浅色。
- 统一语义色覆盖表单、弹窗、帮助、模型卡片、图表和画布连线／控件；窄屏顶栏将导航置于独立滚动行，语言及外观按钮保持可见。
- Docker前端构建、逻辑测试23/23文件及隔离栈Chromium回归10/10通过，包含真实浏览器关闭／重开、双向切换、语言独立、弹窗、帮助及画布连线。未修改已有工程测试栈，未提交计算任务。

### 2026-11-08 — 生成链性能测量口径修正

- 删除生成至运行准备测量脚本中只改变输出标签、没有切换实现的 `--baseline-bytes` 开关；脚本及帮助明确只测量当前挂载代码，不再将当前链路标为旧实现。旧／新对照须分别执行实际实现，并记录提交、未提交改动、命令、输入和容器限额，不给生产链增加旧格式兼容。
- 原 M3/M4 生成链对照尚缺可复核的旧实现提交与实际命令，暂不作为优化幅度或验收依据；不据此否定当前链路的独立绝对资源测量，也不与具有实际基线分支的合成结果链测量混同。本次不修改生产计算逻辑、部署或工程测试现场。
- Docker 测量命令行及相邻内容／测量回归15项通过，覆盖两种输入入口拒绝误导开关与公开模型实际生成、持久化、恢复、运行目录准备；Ruff通过。未启动求解器，不将准备链验证作为工程全周期验收。
- 修正命令行回归的子进程环境：显式从本次检出的源码导入，避免未设置 `PYTHONPATH` 的 CI 子进程加载依赖镜像中的已安装包，并因错位的部署配置路径提前失败；不修改生产配置加载或增加路径回退。

### 2026-11-08 — 通用资源可见性与耗尽收口

- 任务详情展示最近阶段观测到的 Worker 共享内存／交换空间限额、用量与容器生命周期峰值。当前 Docker/Linux 使用 cgroup v2，不按机器型号适配；无法观测明确为未知，不阻断计算。未设置硬限额不代表资源无限，求解命令的资源批准上限也不是实际资源预留，不引入统一的 8 GiB 工程上限。
- Python MemoryError、执行器确认的 OOM，以及任务进程 SIGKILL 同时伴随 cgroup OOM 计数增加时，记录实际阶段与资源事实并明确失败，不在相同资源下自动重复尝试；现有阶段产物保留，手动重试可复用已提交求解输出。其他进程退出保留真实退出码和未知原因，继续原租约回收流程，不仅凭 SIGKILL 或租约过期推断 OOM。
- Docker 后端邻接回归 209 项、最终资源／任务 API／架构补测 74 项通过，两组存在重叠；真实 512 MiB／无 swap 隔离容器 OOM 实验确认单次失败、释放槽位且不自动重复。前端生产构建、真实 Chromium 资源展示及中英文切换回归 1 项通过。另恢复上一轮 CI 遗漏的两项共享测试夹具注册，模板整文件 14 项通过，未跳过原用例。
- 本次不改部署限额、求解器参数、数学关系、时域或插件选择，不自动扩容或降级模型；不据此宣称全周期工程验收或 `0.15.0` 完成，未更新原工程测试环境。云端 CI 与合并另行收口。

### 2026-11-08 — 分块交接、紧凑参数与结果封存贯通（M3/M4）

- Bundle、storage、检查点、Runtime、恢复和导出贯通同一只读可重复内容协议；小内容使用同协议内存实现。生成检查点提交后替换为持久对象引用并释放生成期矩阵；原始解与回执持久化成功后才清理运行目录，已提交求解的恢复不重跑solver。修正技术模板候选异常的临时traceback循环引用，释放时点不依赖强制GC。
- 配套生成器／适配器使用小头部和有序参数记录，共享同一冻结表达式，按实际求解列位置恢复单位、序列、来源和财务事实；不再为找列重扫MPS或全量解码巨型参数JSON。结果保留一份冻结表示，逐时数据、证据封存和项目ZIP复用内容来源，避免全量解冻和整包文本副本。记录布局归配套provider，通用层不解释其数学记录；没有修改算法选择、求解参数、数学关系或插件替换机制。
- 存储巡检改为只查询存在性及孤儿大小元数据，不读取大文件全文；下载从第一个实际数据块开始读取后才发送HTTP响应头，保持缺失对象的原错误状态，不增加预校验、hash或完整性复核。
- Docker回归分组通过：计算／存储／Runtime／Worker与来源297项、财务98项、全时域及问题复现53项、巡检与存储56项、内容与下载22项、模板及释放／恢复46项、包导入导出邻接104项；部分用例重叠，不相加为总数。生成器／执行器／结果协议与替换注册40项通过；真实Chromium导出流程3项通过。既有Starlette弃用和测试清表外键环警告仍在，未把警告记成失败或静默屏蔽。
- 生成至运行准备的旧／新性能对照暂不作为验收依据：测量脚本的原 `--baseline-bytes` 开关没有切换实现，须补齐实际旧实现提交与运行命令后再核定对照。另一次十万列合成主解从适配至归档的峰值RSS247.4→180.6MiB，总耗时3.24→2.39秒；一万列内存略增，归档子阶段变慢，该结果链脚本具有实际基线分支。两组均无swap、未用tracemalloc，容器同额度但有宿主并发噪声；不将合成主解当作工程解，不宣称普遍提速。
- 同一冻结工程输入完成8GiB／无swap的生成、持久化、释放、恢复和运行目录准备，只读原数据、不领取原任务且未启动solver。该比较点通过不表示内存余量充足或后续求解资源已验证；开发阶段完成不替代精确提交的云端CI、部署核对及独立工程完整求解／财务／导出验收，`0.15.0`仍未完成。

### 2026-11-08 — 逐行读取与紧凑主解存储（M4 启动）

- 适配器逐行解释已有主解文本，移除整份解的 UTF-8 字符串及 `splitlines` 行列表；按原始列位置保存一份双精度数值数组，变量、分量、序列和财务事实共用。不改变外部文法、结果形状、求解状态、单位换算或财务累加顺序；保留原有实际输出边界错误，不增加内部预校验。
- Docker 定向回归 104 项通过，包含新增的逐行读取、换行形式、精确二进制数值、零列／单列／十万列表示及缓冲后 UTF-8 失败验证，并覆盖原适配器、财务执行、真实 HiGHS、计算链、Worker 进程及架构门禁；相关文件 Ruff 与差异检查通过，帮助中心 49 章节清单生成成功。
- 相同 Docker 2 GiB／2 CPU 额度下，十万、三十万及一百万列公开合成主解各 3 次普通运行。一百万列的进程峰值 RSS 中位数约 200.0→79.9 MiB，主解表示约 30.95→7.80 MiB；解析耗时中位数 0.395→0.447 秒，约增加 13.3%，不宣称解析提速。该对照不含结果投影或封存，不使用 tracemalloc，不把局部 RSS 当作完整工程 cgroup 峰值或全链验收。
- 本次仅完成 M4 的主解读取起步；小头部／有序参数记录、共享表达式引用、直接列映射及结果分块封存仍未完成，M3 的端到端内容交接也不由此替代。未部署、未修改原工程现场或发起工程长求解，不宣称 M4 或 `0.15.0` 完成。

### 2026-11-08 — 分块内容目标契约与单一 MPS writer（M3 启动）

- 在 Bundle、存储、生成器、运行时及 Worker 正式文档中明确只读可重复分块内容的生效目标、所有权与释放时点：生成器保持纯转换，检查点提交后改持对象引用，原始解及回执提交后才清理执行目录。不引入另一套契约版本、执行模式或摘要复核；目标契约不代表生产链已经迁移。
- MPS 格式化改为逐记录产生，公开最多 64 KiB 的字节块；显式全文调用复用同一 writer。保持行列顺序、数字格式、目标偏移、整数标记、上下界及取消／fencing 语义，未改数学关系或求解选项。
- Docker 定向回归 65 项、架构门禁 31 项通过，覆盖分块字节等价与可重复读取、直接写文件、有界缓冲、跨块 UTF-8、停止、既有最终矩阵、完整时域真实求解及 Worker 进程；相关文件 Ruff 通过，帮助中心 49 章节清单生成成功。尚未迁移生产 Bundle、存储、检查点、Runtime 与导出交接，未验证完整工程资源峰值，不宣称 M3 或 `0.15.0` 验收完成；未部署或启动工程长求解。

### 2026-11-08 — 共享最终数值矩阵与显式位置映射（M2）

- 分析与最终矩阵共享符号身份和实际仿射行；技术、容量、母线、闭合端口与逐步规划关系直接复用数值行，互斥、建设及财务精确转换向同一存储追加辅助列行，不再恢复并长期保留全量线性 DTO 对象图。传播缓冲与最终符号身份分离，最终矩阵不钉住分析界及队列。
- 集中分配唯一求解行列顺序及位置映射；MPS writer 使用紧凑数值转置，来源目标使用数值索引，公开来源与结果声明形状不变。小型公开线性 DTO 仍可接入同一 writer，检查视图按需恢复单个对象；可信列声明不重复逐项类型校验。
- 拆开独立时序声明与容量约束转换，声明入口无需先运行关系分析。公开 campus 的 131,401 列、122,641 行完整 MPS（34,087,664 字节）、单位、财务事实、分量、时序和来源声明与 M1 基线逐字节一致；首列、重复项、零界、整数标记、常数／RHS、取消及来源定位保持。
- 同一 Docker 额度下三档公开规模各 3 次普通运行：10 万行的峰值 RSS 中位数约 266.8→182.9 MiB，矩阵装配 1.158→0.238 秒，完整 GC 累计耗时 0.429→0.025 秒；含分析及文本写出的总耗时仅 7.541→7.141 秒，5 万行总耗时约增加 6.3%。不把局部装配改善当作普遍的全链提速，原始数据与测量限制已保留。
- Docker 最终定向批次 115 项通过（2 项既有重型测量未重复执行），财务／项目／结果批次 152 项、网络／系统方程批次 49 项通过，范围重叠不累加。新增与紧凑存储相关文件 Ruff 通过；大型项目生成器与既有模板测试无新增 Ruff 问题，保留基线既有问题；差异检查通过。MPS 文本、参数 JSON 与 Bundle 字节交接仍待 M3／M4，不宣称完整工程低内存构模、云端 CI 或 `0.15.0` 验收完成，未部署或发起工程长求解。

### 2026-11-08 — 紧凑存储关系与界分析（M1）

- 同次构模共享符号与来源，逐槽上下界、实际逐行非零项、来源和步号使用紧凑数值存储；技术模板绑定直接交给分析存储，最终消费者按需恢复当前行，不再长期保留分析关系和逐步嵌套 DTO 两套对象图。
- 等式索引仅保存原行位置，相关表达式按需构造精确替换；稀疏依赖改用紧凑索引，初轮用确定顺序游标，重入队用数值 FIFO 和待处理标记。变化系数、状态连接、别名项、未知／单侧／零界、来源缺失与空来源、冲突恢复、传播顺序、预算及保守定向舍入保持不变，不关闭 GC 或放宽租约。
- 公开递增关系模型在相同 Docker 额度下各运行 3 次：50,000 步的峰值 RSS 中位数由约 152.3 MiB 降至 65.5 MiB，耗时由 3.716 秒降至 2.993 秒；小规模固定开销仍存在，不承诺所有规模均等幅改善。原冻结输入在原比较额度下完整通过关系收集和界分析，无冲突、预算耗尽、换页或 OOM；原始指标留在私有验收目录。
- Docker 最终性质／结构、跨模块及项目／财务／结果批次分别 86、100、124 项通过，覆盖公开 campus 完整 MPS 等价、时变与滞后、队列顺序、来源定位、条件转换、建设费用、VAT／所得税及结果适配；Ruff 与差异检查通过。未执行云端 CI、部署或工程长求解。
- 本片仅完成关系分析；最终线性 DTO、矩阵写出、整包交接及结果声明仍须按 M2～M4 收口。不据此宣称全链低内存构模或 `0.15.0` 工程验收完成。

### 2026-11-08 — 隔离任务解释器与租约控制循环

- Worker 将每次尝试放入独立解释器进程，控制进程继续负责心跳、续租、到期回收及停止通知，避免构模／后处理的 GIL 与完整 GC 长停顿阻塞控制循环。子进程从同一部署组合根装配依赖，不继承数据库连接、provider 实例或大文件内存；现有阶段检查点、业务终态与 fencing 规则不变。
- 修正任务子进程误用服务启动装配：数据库初始化与运行依赖装配分离，任务不再重装触发器或播种管理员，避免与正常项目读取／任务事务争锁。原服务入口仍负责数据库初始化，不增加等待重试、租约放宽或内部重复验证。
- 跨进程停止事件贯通租约隔离与 Worker 退出；正常结束、异常退出、启动失败和退出宽限均有进程收拢。进程异常不伪造业务终态，未交付阶段仍由原到期回收路径恢复，不关闭回收、不复活过期 token、不提高重试次数或拉长 TTL。
- Docker定向及相邻回归126项通过；最终Worker正式命令入口等8项专项复验通过（范围重叠，不累加），涵盖GIL停顿期间心跳／续租／隔离、进程生命周期和公开小模型真实HiGHS求解封存；Ruff通过。此修改不改变数学关系、时间步、互斥、求解预算或求解器参数；尚未实现全链低内存构模，不据此宣称工程全周期验收或0.15完成。
- 任务装配修复后，Docker后端定向及邻接回归85项、原失败的完整Playwright第二分组14项通过；独立PostgreSQL对照验证任务装配不再与普通项目读取事务发生触发器DDL争锁。本次4个Python改动文件Ruff通过，验证范围不累加为全量或完整工程验收。

### 2026-11-07 — 分段保存计算产物并恢复后处理

- 正式定义阶段交接契约后，实现prediction/generated/execution检查点，使用现有对象存储和尝试owner引用，不新增业务表或版本兼容层。生成包在求解前保存；原始输出及真实回执在临时区清理前保存。接收失败保留未交付临时产物并报错，不冒充持久化成功。
- 新尝试根据同一任务已提交的阶段继续：复用实际预测，已有生成包时跳过构模，已有执行产物时跳过求解。原回执身份不改写，最终证据归当前有效尝试；最终发布失败时不产生半成品业务结果，先前检查点保留。历史任务没有检查点时仍须重算，不能找回已丢失的解或恢复求解器搜索树。
- 最终封存复用原对象；多轮计算不再常驻所有中间轮Bundle和原始输出字节。空队列时从数据库发现已排队任务，补齐回收提交后队列消息未发出的中断窗口；同任务领取使用行锁。未改变数学模型、时域、互斥、求解参数或Bundle字节契约，尚未完成全链流式构模。
- Docker中真实HiGHS阶段中断恢复、最终提交回滚、租约及架构门禁107项通过；预测专项35项（含耦合第二轮中断恢复）、跨年全时域12项和相邻适配／财务／Worker回归45项通过。独立PostgreSQL并发探针核对回收与领取各一次、槽释放、原快照及新旧token隔离。
- 收口将租约行锁限定在阶段发布处，不跨大文件写盘阻塞续租；写完时资格已失效则回滚元数据和引用。顺序／失效回滚两项及三种真实求解恢复共5项定向通过（三项与前述回归重叠）。
- 修正草稿切换浏览器测试的会话准备：经真实退出入口结束会话，不再注入失效会话标记或批量中止请求；原零错误与冻结输入断言保留，Docker Chromium原失败用例通过。10万／20万列合成适配负载分别约1.20／1.55秒、峰值149／240MiB，仅为受限资源下的适配器测量，不外推完整工程耗时。
- 既有工程部署、数据和历史任务未动，未追加工程长算；云端CI及后续部署另行收口，不据此宣称0.15验收完成。

### 2026-11-07 — 设备面板明确展示模型身份

- 设备面板在模型名称旁显示后端真实模型ID，悬停提示及无障碍名称一并包含ID；同名项目模型可以直接区分，不增加另一套身份或版本字段，不自动替换已有实例。
- Docker前端构建及隔离栈Chromium回归通过：经真实界面保存两个同名模型，核对各自ID，按ID拖入第二个模型并确认实例绑定、默认参数和刷新后保留。测试未创建工程计算任务，未修改原工程现场；不据此宣称工程模型已校准或0.15验收完成。

### 2026-11-07 — 回收重启遗留的过期尝试

- Worker在槽门禁之前按资源池回收到期租约，同一短事务内停止旧尝试、释放槽位并记录原因；未达到重试上限的任务按原快照重新排队，已取消或次数耗尽的任务不自动重跑。取消的批量任务保留已完成样本和部分完成结局；旧进度及尝试记录保留，新领取产生新token。
- 续租和写回资格同时检查实际到期时间，不能因租约尚标为active而继续续活；PostgreSQL租约行锁将回收、续租和结果写入串行化，旧token不能复活或迟到提交。
- Docker租约／会话／装配与既有真实小型Worker求解封存回归66项、架构及公开边界32项通过；独立空PostgreSQL双回收探针确认只有一次回收／排队、槽释放、原快照保留及新旧token隔离。Ruff通过。本次恢复是完整重试，不提供尚未实现的原始解检查点或免求解恢复，不将服务恢复记为原始解已保存。

### 2026-11-07 — 结果分量恢复复用列索引

- HiGHS结果适配器的声明分量恢复复用已建立的列名索引，不再为每个仿射项扫描完整列名列表；MPS列序按行读取至列段结束，不再完整解码并创建全文件行列表。保留同次主解、项累加顺序、单位换算及缺失引用的原错误语义，不改变数学模型、求解策略或公开契约。
- 在既有两列分量夹具中禁止调用线性查找，覆盖首列索引0、多分量与单位换算，并检验MPS列段逐行读取；Docker适配器及小型财务同次解回归31项通过，Ruff通过。本次不重跑工程长算，也不热更新或重启正在适配结果的Worker。修复不会改变已加载旧代码的活动进程，不能据此宣称现有工程后处理已加速或0.15验收通过。

### 2026-11-06 — 切片D2含税、跨期与LP方法调查收口

- 复用现有公开两年N/F模型与同一生成、原矩阵诊断和结果恢复链，补齐无税／VAT及所得税／期初亏损三种显式输入的原模型与LP对照，各3次共18次；输入变化只用于诊断，不称为等价优化。税务聚合行超过8,700个非零元的样例原生求解仍低于0.52秒，原模型构模中位数约18.8～21.6秒，不能据稠密行数量推断长算原因。
- 从同次实验的原生列值恢复并核对年度现金流、VAT留抵与亏损结转；相同年度运行量不意味着相同年度税后现金流。另对同一公开campus连续松弛做6次LP方法对照：默认法均限时，内点法均在约23.6～27.6秒返回原生最优状态，但仍含1,015个分数二元；精度告警、交叉及清理日志和原始单位残差全部保留，不将其当作原MILP主解或生产策略。
- 完成旧现场只读证据审计：可确认失败退出及调用栈，原生搜索日志／矩阵和当时主解状态不可回溯。“未发布解文件”不能推断“未找到可行主解”，原工程唯一长算根因保留未知；没有补造历史结果、改现场或重算长任务。
- Docker定向、适配器邻接与既有两年N/F同次结果回归57项通过，Ruff通过；18份税务实验报告的手算核对通过。D2按可复现对照及已知／否定／未知证据边界收口，生产算法、模板、协议、容差及运行服务未改。剩余D3／D4不以调查收口代替优化及工程验收，云端CI另行收口。

### 2026-11-06 — 保留最优性容差内的实际MIP间隙

- 补正阶段C审查遗漏：HiGHS的`kOptimal`可伴随容差内非零Gap，垫片不再把MIP界和Gap覆盖为目标值／0；仅最优LP无MIP统计时采用目标值／0。结果页与导出继续沿原封存通道显示，不更改容差、求解状态或模型。
- Docker真实100列／50行合成MIP显式使用50%最优性容差，复现原生`kOptimal`、约9.17%间隙而旧垫片写0的差异；42项相邻适配／真实求解回归通过，另核对最优LP仍采用目标值／0。生产默认容差没有改变。此为结果记录修正，不是性能改进或工程验收。

### 2026-11-06 — 切片D2首批根LP与输入约束对照

- 新增仅显式Docker运行的诊断工具，复用D1完整生成链，记录原生预处理／搜索日志、真实主解／界／Gap及原矩阵残差；分开统计分数二元与物理互斥两因子同时为正，不从变量名推测设备语义，不改生产算法。
- 公开两年campus在固定2CPU／4GiB、2线程、seed=0下完成4组各3次独立进程测量。原预算下MILP均超时且节点为0、强分支／切割迭代为0，独立LP也均超时；显式改变全期预算后，MILP均在根节点容差内最优，独立LP均有730个分数辅助二元、但35,040对技术互斥无物理同时流。预算对照改变输入，不称为提速优化；30秒是原生软时限，实际执行墙钟另行记录。
- 小型真实求解反例说明：购售价格差、充放损耗都不足以普遍保证互斥冗余；重复输入不允许直接重置或复用首次状态轨迹。Docker定向与邻接回归29项通过，Ruff通过；未修改GUI，不重复已有浏览器验收。
- 本批只完成公开根LP／预算／互斥及状态反例取证，公开campus无税则。含税性能和原工程长算原因仍待单独取证，不据此宣称D2全部完成或批准删互斥、近似压缩和修改用户预算；原工程现场保持不变。

### 2026-11-06 — 启动切片D的分段性能调查

- 公共Roadmap明确D1基线、D2单因素根因对照、D3最小等价优化、D4工程交接顺序；新增仅显式Docker运行的公开campus测量工具，复用现有关系、界传播计数及行列来源，不改生产模型或求解协议。
- 固定2CPU／4GiB、独立进程首次观察：公开一年构模13.29秒、求解2.62秒；两年构模29.11秒，在30秒原生软时限下尚无可行解。另显式改变公开全期预算后返回容差内最优，属于输入对照而非等价优化。单次结果不作提速承诺，也不直接解释原工程长算。
- 界传播约占普通构模时间一半；另行cProfile观察有理数及外向舍入工作，诊断开销与普通计时分开。2项轻量统计／对照检查及Ruff通过，未新增每轮全年性能门禁。
- 本轮只交付D的调查入口及第一批证据，不宣称D2／D3完成，不压缩时域、删除互斥或改变用户预算，不操作原测试现场，不宣称0.15退出标准完成。

### 2026-11-06 — 求解时限状态与同次可行解回传

- HiGHS正常达到时限不再按进程崩溃处理：有完整可行主解记为`feasible`和受限结果，没有可行解记为`not_solved`和证据不足；仅`kOptimal`记为已证最优。真正执行错误、监督强杀、取消、OOM和租约隔离仍保持原失败／中断语义，不读取残留文件。
- 同次封存终止原因、可行标记、目标、最优界及原始相对Gap；有可行解时沿原链恢复方案、曲线与财务事实，未知数值不补0。结果页、重新评估和Excel消费相同封存摘要，目标常数与单位只恢复一次，不因任务完成或Gap小改称最优。
- 用户求解时限保持不变，Bundle进程壁钟另加60秒启动／读写预算，仍受部署总上限约束；自有契约继续只维护当前`1.0.0`，不增加协议兼容层或新任务状态。
- Docker后端定向两组分别94项、70项通过（范围有重叠，不累加），最终镜像的真实HiGHS时限及适配专项分别3项、4项通过；前端构建、23份逻辑测试及两项小型真实求解Chromium回归通过。另用明确标记的隔离展示夹具检查超时有解／无解页面，夹具不当作真实求解或工程验收证据。
- 本次不修改设备、物理／财务关系、运行时域或互斥策略，不部署到既有工程现场，不重算旧任务；不据此宣称长时求解性能、独立工程全周期验收或`0.15.0`完成。云端CI及合并另行收口。

### 2026-11-06 — 独立工程方案的建模指引纠偏

- 使用者指南明确方案物理边界、无成本绑定与停运的区别、单位出力模型不自动附带交流限额／弃光，以及完整来源分配的责任；关系继续由模型与系统方程文档表达，不新增设备专用栏目。
- 更正已交付能力的过时限制：可选建设与费用发生条件、统一关系派生界、部分净成本的命名资产及冻结基准比较；不要求用户填参考大数、正最小容量或通过删除税则绕过问题。
- Docker离线检查修订文档的结构和本地链接；与私有工作文档一起核对模型／公式语法、费用条件、资产引用及零规模金额，不进行真实项目保存或场景求解，不以此代替完整装配及用户验收。
- 本次只修订工作文档与使用说明，不修改程序、设备目录默认值、测试部署、项目草稿或历史任务，不提交新的工程计算；不据此宣称求解问题或0.15验收完成。

### 2026-11-06 — 帮助中心正文管道符解析修复

- 修复帮助正文中 `purchase|sale`、`mandatory|optional` 等普通管道符被误判为表格起点、解析游标不前进而使浏览器卡死的问题；表格起点判断复用于段落截断与表格解析，保留真实表格、代码块和章节导航。
- 增补普通管道符、段落紧接表格／水平线及全部发布帮助正文的解析回归；浏览器回归使用已有账号遍历真实目录并核对装配格式章节及刷新，不新建账号、项目或计算任务。
- Docker 前端构建、33 项帮助逻辑检查通过，覆盖49篇实际发布正文；Chromium真实目录遍历、正文标题、表格／代码及故障章节刷新回归1项通过。未运行全量 CI 或重新执行工程求解。
- 本次只收口帮助中心修复；不改求解模型或超时处理，不据此宣称工程求解、全周期验收或 `0.15.0` 完成。

### 2026-11-05 — P5 阶段收口，工程测试统一纳入 `0.15.0`

- 按用户裁决确认 `0.14.5` 开发里程碑完成，保留原退出审计记录；P5 独立阶段完成收口，不再作为单独开发或重复验收阶段。原 P5 测试职责全部归入 `0.15.0`，不将范围归并记为尚未执行的工程测试已通过。
- `0.15.0` 统一维护 Provider 扩展和工程用户验收清单，覆盖部署与账号、案例数据、通用文档与建模、独立方案冻结、全周期求解、物理与财务核对、结果导出和项目包往返；复用仍适用的既有证据，未完成测试继续按该版本的退出标准执行。
- P4 不再作为强制前置阶段，不预设模型压缩或提速交付；后续仅对实测发现且可复现的性能问题开展有正确性对照和资源目标的优化。
- 本次仅调整阶段状态、验收归属及入口说明。Docker 中8份文档／导航、76条本地链接及代码块检查通过；未重跑求解或浏览器测试，未修改生产代码、运行服务、用户数据或正式产品版本，未执行正式发布。

### 2026-11-05 — P3 网络与财务联动验收收口

- F3 随 PR #52 合并（主线 `6d946f4`）。审查修复基准金额的项目本币转换与实际消费期间检查；不新增汇率系统、协议版本或可信运行链的重复校验。修复提交 `25e1ba7` 的四路后端、四路 Chromium、前端逻辑及 CI Gate 通过；冷启动与 PostgreSQL 并发专项按选测跳过，不计为通过。
- 新增公开两年、17,520 步的 N/F 联动验收：独立求解两个效率及单位投资不同的方案，核对实际端口母线、悬空端口关闭、传输损耗、系统计量、跨年累计状态与规划规模。系统实际计量进入命名收入，资产投资按独立发生/支付安排入账，VAT、派生税、所得税与折旧均消费同次解。
- 逐期手算核对候选现金流 `[-220, 322.84, 293.0608] CNY`、基准 `[-165, 311.6004, 281.6988] CNY` 与差额 `[-55, 11.2396, 11.362] CNY`，目标和评价 NPV 一致；延期款和评价期后到账税款不提前记现金，资产账面值不当作回收款，冻结金额保留原精确字符串。
- 本地 Docker 联动验收1项、相邻网络及财务真实求解55项通过；另独立复核 F3、F2 边界与架构74项通过（分组有重叠，不累加）。本次仅增加验收及状态记录，不改生产模型、算法、运行服务或用户数据。P3 的 N1/N2/N3、F1/F2/F3 分别随 PR #46/#48/#49/#50/#51/#52 交付，联动退出证据见本次验收 PR；后续剩余 P4、P5 及 0.15 的扩展验收，不以本次收口宣称独立工程盲测或 0.15 完成。

### 2026-11-05 — 冻结基准与差额评价的 F3 执行链

- 评价确认支持 absolute、reference 与 difference；明确选择可访问任务的精确证据，或填写用户声明的基准。提交时冻结所选值、单位、期间、选择器和来源，不求解额外基准、不读取最新草稿、不建设汇率系统。未选取到的量按别名报错，不补零。
- 冻结量沿现有命名金额、标量约束、统一关系及来源链进入同次模型。difference 使用双方分别计税后的候选减基准现金流，目标和 NPV／IRR／回收期消费同一差额；reference 不自动扣减基准，也不对差额重新计税。
- 任务页提供通用比较文档入口；载入本地历史任务时转为 declared 并保留冻结值，修复对象形态重载后文档变空的问题。结果页及 Excel 区分原候选、基准与差额，项目包保留原证据和来源，不伪造导入任务身份。
- Docker 后端定向两组分别125项、61项通过，覆盖输入、权限、精确证据选择、金额/期间/税额选择器、真实 HiGHS 差额与约束、同次结果恢复、项目包与 Excel；前端构建及四份逻辑测试、真实 Chromium 提交／求解／结果／Excel／重载1项通过。云端 CI 与合并审查待完成；本轮不含 P4 时域压缩、P5 独立工程实测或生产部署，P3／0.15 尚未宣告完成。

### 2026-11-04 — 命名费用与金额引用的 F1 执行链

- 财务文档支持同一驱动的独立命名费用项、带单位和期间的仿射金额及参数覆盖；规划通过明确引用把金额接入标量约束。命名项复用原费用、税务、建设发生条件及同次求解关系，金额定义自身不新增收付；只有显式净现金消费才按方向记账一次。
- 只分析实际消费的金额闭包，沿统一关系、界查询、单位转换与来源链绑定设备、系统量、费用、购售电、需量及维护来源。系统量的非负计量可由实际技术关系证明，不能证明时定位金额来源、系统块、变量与步；未交付的税额和基准来源明确拒收，不以能力标记伪装支持。
- 通用完整文档与表单往返保留命名结构及精确小数；结果页及 Excel 读取同一封存成本明细和金额，不重算或重复现金。覆盖绑定同一不可变画像对象，不能因画像 ID 相同而误用旧参数；结果恢复不再改动已生成的数学模型。
- 修正CI发现的初始化职责回归：金额消费闭包在完整关系汇集阶段形成，纯技术符号及模板初始化不提前读取财务；同步Worker精确封存断言，保留新增成本／金额字段及无适用项时的空集合语义，不放宽字段比对或增加缺失财务回退。
- Docker 最终财务、契约、边界、导出及真实求解定向187项通过；相关旧消费者、财务和来源回归分组通过；前端构建及20个逻辑文件通过，真实 Chromium 的F1编辑／求解／历史冻结／Excel数值核对和N3相邻回归共2项通过。云端 CI 与合并审查另行验收；本轮不含 F2/F3、完整独立工程实测或生产部署，P3／0.15 尚未完成。

### 2026-11-03 — 网络关闭边界执行链收口

- 未连接的输入、输出及双向端口逐步取零，包含未被技术方程或计费引用的端口；预定义数据、blind接口和内部状态不因缺边关闭。真实外部供给、外送或排放由显式源汇连接承担，不保留燃气或电网特例。
- 装配域统一给出端口母线及关闭集合，生成器把关闭关系先汇集后交统一分析，再展开同次模型与来源行；不加预求解、参考上界、终期状态、自动补边或内部重复校验。移除按无来边、源汇数量及供需峰值估计阻断的旧判断。
- 提交只对实际需要关闭的端口核对所选生成器能力，缺失时定位设备及端口；配套内置生成器声明network.closed_ports。复用现有序列和来源输出，不新增页面或输出类型。
- PR #48 已按提交 `c7cc8e6` 完成审查，Docker CI #41636683151 的四条后端、四条 Chromium、前端逻辑与 CI Gate 通过后合并；冷启动及 PostgreSQL 并发初始化专项按选测规则跳过，不计为通过。N2完成收口；未改现有部署或用户数据，N3系统方程、财务后续切片及P3整体仍未完成。

### 2026-11-03 — 网络与通用财务的目标契约收口

- 在正式格式页定义网络关闭边界、系统方程的局部变量/引用/状态及结果选择，财务命名项、金额来源、独立发生、支付、资本化及派生税的目标结构；评价确认定义独立冻结基准、仅引用与分别计税后作差的区别。同次输出、覆盖及能力边界配套说明。
- 根据契约复审补齐税额引用→同次封存→基准选择的逐项对应、重复收付逐发生项的VAT确认及覆盖、命名金额/基准的标量约束写法，以及设备/系统序列公共目录、分页和导出身份；更正计税反例的候选/基准顺序。只闭合既定输入输出接口，不新增税务工作流、技术基准引擎或额外校验层。
- Roadmap明确N2/N3、F1/F2/F3的依赖、验收及排除项；来源策略不自动推断，差额评价不偷换成增量计税。保持自有契约1.0.0、YAML/后端中心及现有关系汇集、界分析和来源链，不增加专用表单或第二套计算引擎。
- 本条记录文档交付，不是新增程序能力；N1已随PR #46合并，其余切片仍待契约审查、实现和验收。未修改生产代码、运行服务或用户数据，不宣称P3整体或工程实测完成。

### 2026-11-03 — 端口网络的理想连接执行链

- 装配检查与内置生成器共用装配域的纯端口分区；公共母线只包含理想连接实际引用的端口，同实例同载体的输入、输出不自动合并。设备内部守恒、效率与容量继续来自其 YAML 方程。
- 原连接字段、自有 `1.0.0` 契约及通用编辑入口保持一致，现有冻结对象不回写；重新计算应核对端口连线，不通过补边恢复旧的设备级短接。
- 删除“可再生电源且无外送、无储能即不可行”的装配推断；没有外送连接不等于存在余电，自用供需仍由实际方程与同次求解判断，不自动补外送边。
- 本片只交付理想连接及其同次计算链。未连接端口的完整边界、显式分配和跨期来源归属，以及财务后续切片仍属 P3 剩余范围；不宣称来源限制或 P3 整体完成。

### 2026-11-02 — 界冲突诊断的实际时步补齐

- 关系界分析将绑定关系的轴与实际索引传至原冲突诊断链，不再将逐步冲突固定标成标量0。三步状态递推反例中，触发冲突的关系位于 step=2，即使冲突发生在前一步状态变量，仍报告 step=2；标量冲突继续报告 scalar/0。
- 本次仅补齐现有来源定位，保留传播、冲突判断、成功模型和完整精确 MILP 策略，不增加校验层、协议版本或变量名解析；不重新开启 P2 主体开发。

### 2026-11-02 — P1/P2 审计三批整改与阶段退出

- 正确性、重复工作优化及结果出口三批整改分别随 PR #40、#42、#43 合入主线。结合既有关系、来源、资源与策略证据，以及建设／费用／税务同次解和公共用户链验证，P1/P2 当前范围完成收口，不再列为待开发阶段。
- PR #43 的实现提交 `46d6d49` 通过 Docker CI #41448301945：后端172项、Chromium33项、前端逻辑4份通过；5项 PostgreSQL 专用环境测试跳过，冷启动及数据库并发初始化专项未运行，不计为通过。原本地定向与交互验收证据保留在 PR 审查评论中；本次状态文档只补结构与目录检查，不据此增加一轮业务验收。
- 生产继续采用完整精确 MILP；界分析只提供已有证明及精确转换所需条件，预算结束保留已证明界，不以未取得界代替不可行或无界判断。不增加默认辅助 LP、全局消元或另一套预求解流程，也不宣称任意模型的最紧界或通用提速。
- Roadmap 剩余阶段从 P3-N／P3-F 开始，随后为 P4、P5；原 P2 本地实施计划归档，正式规则继续归开发者指南。完整独立工程实测与专项验收尚未完成，`0.15.0` 保持进行中。

### 2026-11-02 — 建设决策的结果页面与报告收口

- 已封存的建设单元、实例、方式、布尔建设状态及带单位规模接入结果页，并在 Excel 独立“建设决策”表中导出；物理规模按 JSON number／数值单元格传递，金额仍为十进制字符串。
- 展示和导出不按容量阈值另算建设状态，保留未建设零规模、必建零规模及正常建设的区别；无声明时明确显示。没有新增专用业务输入表单、第二套财务计算或运行期重复校验。
- 加强真实 HiGHS 零建设下付款、年费、计税折旧和显式回收的数值断言；公开规划保存重开、修改当前输入不改旧任务、当前／历史项目包的建设声明、费用条件及范围金额来源，均沿既有入口验证。财务／规划结果浏览器回归沿用原场景并增加必建零规模分支，不移除热泵或原正容量场景。
- P1 的 S4 已随 PR #37 合并，原一次实施计划归档；Roadmap 不再把 P1 写成待开发。P2 本批完成结果出口的实现与定向验收，云端 CI 及最终阶段退出仍以对应 PR 审查为准；P3-N、P3-F、P4、P5 和独立工程验收保持后续范围，`0.15.0` 尚未完成。

### 2026-11-02 — 求解前界分析的重复工作收敛

- 同次分析已绑定的普通仿射行供最终矩阵复用，互斥仍在取得实际界后精确转换；传播复用单行区间总量并取消由同一行自身收紧引起的重复访问，保持时变系数、状态连接、保守舍入及来源。
- 关系绑定、索引及传播接入既有协作停止信号。预算耗尽时仍可使用已证明的界；固定残值先利用可化简分支，缺界诊断区分所需表达式的上侧与下侧。输入边界检查、转换条件及求解器可行性判断的职责在生成器指南中明确。
- 公开单年合成模型同镜像、2 CPU/2 GiB 的 AB/BA 构模对照中，生成耗时中位由 15.01 秒降为 10.92 秒；该输入的 MPS 与参数逐字节一致，进程内存高水位基本持平。此为两组样本的本机构模证据，不包含求解时间，不作通用提速承诺；完整工程实测与后续阶段仍未完成。
- Docker 中模板、来源、传播及激活定向62项通过，互斥、VAT、所得税等消费者定向79项通过；另有两年多实例矩阵对照通过。此处只记录本地验证，云端 CI 与最终合并另行验收。

### 2026-11-01 — P2 建设与金额来源能力闸门补齐

- 内置生成器明确声明建设激活、费用发生条件及指定范围金额来源三项能力；任务提交使用所选描述符检查实际声明的关系及同次财务事实恢复能力，缺项返回带触发字段的 `TASK-REQ-007`，不创建任务或快照。
- 空建设单元、always 费用和没有新增成本实例的闲置来源不额外要求能力；不按生成器名称或契约版本猜测支持，不在 Worker 重验或提交时预求解上下界。
- 按云端 CI 相同的 Docker 镜像构建与 Pytest 入口，本地任务提交、财务、P2 求解恢复及架构定向回归127项通过；未重复浏览器或完整工程案例验收，不据此宣称 P2／0.15 完整完成。

### 2026-11-01 — 统一单一当前契约规则

- 用户裁决：产品 2.0 正式发布前，自有契约一律固定 `1.0.0`，只维护当前结构与语义；产品 1.0 仅作小范围测试，不建设旧版兼容和迁移系统。历史日志中的版本数字是历史事实，不是当前支持矩阵。
- PR #38 按用户要求合并；合并时 CI 仍有一条后端 lane 失败，不能视为 P2 完整验收。后续版本统一与剩余缺陷按实际验证记录，不以此次规则修订宣称业务通过。
- 已统一当前设备、数据、装配、财务、计算、任务快照、结果及项目包契约和内置生成/适配引用，公共样例、前端生产者和测试同步更新；只保留一份当前装配 schema，移除主版本兼容判定和装配版本范围/别名。第三方程序版本、产品元数据和内容 revision 保持不变；不改历史数据或部署服务。
- Docker 主组定向475项通过、5项跳过，补充注册/Bundle/边界36项通过；前端构建及19个逻辑测试文件通过，正式文档链接与示例检查通过。本轮未重新执行浏览器端到端、全量回归或独立工程案例，不据此宣称原 PR 的全部业务问题已解决。

### 2026-11-01 — 建设激活与资产来源正式目标契约

- 明确建设单元、活动规模区间、实例成本发生条件和初建金额来源范围；固定费用不自动随选建消失，同类实例不共享或借用首个实例状态。固定残值与比例残值并存，固定残值按明确来源的计税基础处理，不按映射顺序、参考规模或 epsilon 决定。
- 固定装配 `6.0.0`、财务三件套 `7.0.0`、生成器/适配器 `8.0.0`/`7.0.0` 及财务封存 `4.0.0` 的目标组合，明确文档往返、冻结、带单位建设结果和版本切换；不新增设备专用表单，也不机械升级未改变的外层协议。
- 本次只发布正式目标契约及路线图说明，未修改实现、部署或案例资料。P2 的 S3 实现与完整阶段验收尚未完成，不能据此宣称新能力已交付或 `0.15.0` 完成。

### 2026-10-31 — P1-S3 模板复用与直接行生成收口

- PR #36 已合并。技术方程与逐步规划约束在单次构模内复用编译结构，绑定各步实际系数及独立决策列；普通仿射关系直接生成最终约束，减少局部到全局的中间行复制。公开降级与项目构模使用同一求值内核，保留初值、跨块／跨年状态、既有互斥转换和同次解输出。
- 实现提交 `2c83be6` 的云端后端2427项、Chromium13项及前端逻辑通过；主审独立 Docker 定向96项通过。跳过项、冷启动、数据库并发专项及独立工程实测不计为本轮验收。
- 同环境两年合成模型中，本次直接行优化相对上一版 S3 的构模耗时中位减少约14.8%；主审另测公开单年完整生成，相对冻结 S2 测试参考减少约11.4%。比较对象与范围不同，不相加；测试参考不是完整旧版本，生成耗时不包含求解，矩阵规模不变，不承诺通用提速。
- S1～S3 已收口，P1 尚余来源持久化与集成验收；不引入新界传播、建设激活、网络新语义或决策时域压缩，`0.15.0` 尚未完成。

### 2026-10-31 — P1-S2 完整关系汇集与统一分析收口

- 技术、网络、规划与现有财务关系在条件转换前统一收集；费用 driver、初值、折旧来源、VAT 月度连接及所得税年度／亏损批次形成可检查的绑定关系，实际构模与同次解声明消费同一集合。
- 互斥、月需量、VAT 与所得税复用统一的现有界查询入口；修复独立财务分量声明的初始化及符号使用索引断链，项目模型消费者纳入定向选测。保持已有物理、金额、发生时点与税务语义，不新增公开输入或协议版本。
- PR #35 实现提交 `47e3f5c` 的云端后端204项、Chromium13项及前端逻辑通过；主审独立 Docker 定向138项通过，包含上轮失败入口、线性降级、月需量及税务真实求解。冷启动、数据库并发专项及独立工程盲测不在本轮验收范围。
- S1／S2 已完成，P1 后续为模板复用与分块展开、来源持久化及集成验收；本轮不代表新增界传播、建设激活或完整工程问题已解决。公开样例的行列与产物规模保持一致，不据此宣称任意模型零开销或通用提速；`0.15.0` 尚未完成。

### 2026-10-31 — P1-S1 构模声明、内部来源与测量基线

- PR #34 已合并。规划符号先统一声明，全部实例静态绑定完成后再展开列和技术关系；保留原方程 AST 与内部来源身份，规划接管的初值引用同一决策量。
- 建立公开合成样例的构模、MPS 与元数据测量基线，明确追踪开销及累计 RSS 口径；电池规划测试迁移新阶段入口并纳入定向选测，保留全部物理与真实求解断言。
- 审查提交 `15ebd05` 的云端后端177项、Chromium13项及前端逻辑通过；主审独立 Docker 定向79项、选择器自测通过。冷启动、数据库并发专项及独立工程盲测不在本轮验收范围。
- 当前仅技术关系接入内部骨架，完整关系汇集、统一分析、结构复用和来源持久化继续按后续切片推进；不据此宣称 P1 完成或已取得通用提速。现有公开格式、宪法与运行部署不变。

### 2026-10-31 — 通用建模与计算升级 P0 语义收口（仅指导）

- 明确模型、领域、生成器、求解器及结果解释的职责；统一模型有效域、项目边界与派生界的原则，并区分输入非法、转换能力不足、数学不可行／无界及资源终止。
- 在各自权威章节收敛端口网络、建设激活、金额身份与引用、评价基准及等价优化的目标语义；保留现有发布格式的精确定义，不把未来字段写成当前能力。架构蓝图规范升为 `1.3.0`，架构宪法、产品版本和现有 schema 不变。
- 剩余 P1～P5 计划归入 Roadmap：性能测量前移、互斥策略在 P2 对照评估，网络与财务在公共边界稳定后并行。新公开字段及迁移契约仍须在对应实现切片前定义；P0 完成不代表新增关系已可上传、求解或通过工程验收。
- 本轮仅做文档语义、链接、导航及结构检查，不修改程序、部署或案例输入，不重跑求解与 Playwright；`0.15.0` 尚未完成。

### 2026-10-30 — 规划通用 YAML 编辑与逐步约束用户链收口

- 规划页提供完整 YAML 文档入口，与表单共用保存、修订及冲突恢复；逐步端口引用、禁用关系与精确小数边界在切换、保存和重开后保留。半填表可切换视图，不自动改名或覆盖空名／重名行，保存仍执行正式校验。
- 实现提交 `d76f1fd` 的云端定向 CI 通过：前端逻辑19个文件、Chromium两路共31项通过，包含真实任务与 HiGHS 同次解核对；后端、数据库并发初始化及冷启动专项未选中。主审另完成 Docker 构建、20项文档逻辑检查、浏览器反例复现及单条真实求解回归。
- 同步使用者指南与前端规则；不新增业务专用表单或协议版本。通用编辑链交付不替代独立工程方案的全周期实测与导出验收，`0.15.0` 尚未完成。

### 2026-10-30 — 逐步技术约束同次求解与量纲修复

- PR #32 已合并。内置生成器声明 `technical.step_constraints`，逐条编译后在完整运营时域展开关系，直接使用设备、母线及结果序列的同一端口变量；规划容量保持同次解的标量决策，禁用关系不生成数学行。
- 修复公共表达式将 `功率 × 时间` 与能量误判为不相容的问题；相应乘除及整数幂使用等价量纲，纯功率／能量类别、币种和 SI 数值换算保持原规则，真正不相容量纲继续拒绝。不新增设备专用分支或协议版本。
- 主审合并前独立 Docker 验证93项通过，精确提交的云端定向 CI 通过；合并后量纲修复定向390项及125组量纲恒等检查通过，包含真实 HiGHS、NPV 目标、任务冻结与结果封存，能量常数与等价功率乘时长生成相同数学模型。未重复执行前端或完整工程案例验收。
- 同步公共单位规则及剩余路线图。后续仍需通用编辑入口与独立工程方案的全周期验收，`0.15.0` 尚未完成。

### 2026-10-29 — 逐步技术约束输入与冻结收口

- PR #31 已合并。`step_relation` 支持不可变局部端口引用、表达式、启用状态，以及规划保存／重读、规范装配、项目包往返和任务冻结；外部输入统一核对引用、索引及量纲，规划变量不能占用 `step_duration`。包内当前与历史规划分别使用对应实例和模型上下文。
- 装配、校验器与规范化算法为 `5.0.0`，内置生成器为 `7.0.0`；已有标量规划继续可计算。财务三件套与适配器仍为 `6.0.0`，快照 `5.0.0`、计算配置 `2.0.0` 和结果形状不变，用户示例同步当前引用。
- 内置生成器尚未声明 `technical.step_constraints`：启用逐步关系的任务由 `TASK-REQ-007` 明确拒收；禁用声明完整保留且不生成关系。逐步关系同次求解及通用编辑入口仍待交付，不代表技术网络或 `0.15.0` 完成。
- 主审独立 Docker 定向253项、独立反例及交叉场景5项通过；审查提交 `4f67c51` 的云端定向后端1039项通过、5项跳过，Chromium96项通过，前端逻辑及 CI Gate 通过。冷启动及数据库并发专项跳过；未执行真实工程案例。文档收口只检查链接、示例与差异，不重跑业务测试。

### 2026-10-29 — 跨实例逐步技术约束契约

- 确立 `planning.constraints` 的 `step_relation` 目标契约：显式端口引用、局部别名和同一步仿射关系，复用现有设备变量、规划容量与运营时域。端口限流不等同于来源追踪，不改写母线聚合规则，不新增业务专用表单。
- 此次只提交正式契约和路线图，未修改程序。目标装配／规范化版本为 `5.0.0`，配套内置生成器目标为 `7.0.0`；财务三件套 `6.0.0`、适配器 `6.0.0`、快照 `5.0.0` 和计算配置 `2.0.0` 不机械升版。当前已交付的装配 `4.0.0`／生成器 `6.0.0` 不据此宣称支持新关系。
- 后续按输入与冻结、同次执行、通用编辑验收的顺序推进，再恢复完整工程实测；本条不作为技术网络或 `0.15.0` 验收通过记录。

### 2026-10-29 — 通用财务输入与同次求解链收口

- PR #29、#30 已合并。财务三件套统一为 `6.0.0`；年度固定运维支持固定年费与规模关联项，初建和指定维护支出使用明确金额来源，残值支持确定金额与比例，额外税后净收付由 `net_cashflows` 显式声明。
- 成本整项及子项 VAT、所得税扣除、初建／换新折旧和净现金项目参与同一次优化；生成器／适配器使用 `6.0.0`，财务评价封存为 `3.0.0`，页面和 Excel 展示同次解金额、净现金时点及折旧来源。`CalcSnapshot@5.0.0`、装配 `4.0.0` 和计算配置 `2.0.0` 保持独立版本。
- 同币种年费只换算物理和时间单位，金额币种不变，不新增汇率系统。已有设备引用选择使用权威实例 ID，错误展示使用公开诊断详情，无需为中文名称手工重命名设备。
- 主审 S1 隔离 Docker 定向200项通过；S2 前轮税务／恢复／导出定向70项及最终执行定向8项通过。两 PR 对应提交的云端后端、前端逻辑与 Chromium 必需检查均通过；S2 新增非空净现金、换新折旧经真实 Worker、结果页、Excel 和旧任务隔离的浏览器场景通过。专项跳过不记为已验收。
- 同步用户操作与格式说明；可选建设配正固定费的限制保留。技术网络约束和独立真实案例验收尚未完成，`0.15.0` 仍在推进中。

### 2026-10-27 — 评价年限即时显示与绑定在途上传

- 建设期与运营年限合法时立即显示 E=K+N，不再等待折现率、付款和维护清单填写完成；提交仍执行完整评价输入校验。
- 快速绑定及项目读回在途时禁用上传与样例入口，完成后恢复，避免新上传窗口输入因绑定刷新丢失；补充真实绑定回包延迟回归。
- Docker 定向任务映射测试、TypeScript/Vite 构建通过；本机 Playwright 在隔离应用验证年限显示和绑定前后入口状态，绑定输入丢失已先复现再修复验证。不代表完整 E2E 套件或真实案例求解验收完成。

### 2026-10-27 — 画布连续编辑与任务输入反馈修复

- 画布属性保存按明确字段意图顺序提交，保留后续输入、名称及连接关系；关闭重开侧栏时同步尚未重新编辑的参数、名称和来源，避免迟到回包显示旧值或再次失焦撤销已保存修改。
- 任务评价字段补充就近错误、可访问说明和错误定位；占位示例明确需填写，付款／维护示例保持合法 JSON，解释开工起付款时点 t，不增加业务默认值或放宽后端规则。
- 主审在独立 Docker 栈复测 Chromium 15项全部通过，覆盖编辑竞态、关闭重开、评价错误与建模加载状态；TypeScript、Vite及帮助中心47章生成通过。同步用户操作与前端指导，不代表全量回归或 `0.15.0` 独立对抗案例验收完成。

### 2026-10-27 — 技术流向与购售计费方向解耦

- 合法单向计量接口的 `in/out` 与价格的 `purchase/sale` 独立声明，允许显式源端售电；金额只消费指定接口，保留载体、单位、非负量及双向净值拒收规则，不自动汇总或抵消交易。
- 非负计量检查使用规划接管后的有效下界，不再以被替代的实例旧值误拒；未接管时仍检查固定值，需量计量沿用同一有效边界语义。
- 同步开发指导和用户计费操作说明。实现提交云端后端235项、Chromium7项及前端逻辑1个文件通过；主审独立 Docker 复测37项通过，包含原误拒对照和真实售电税务／现金流封存。不代表全仓全量回归或 `0.15.0` 独立对抗验收完成。

### 2026-10-26 — 配置能力反馈、绑定同步与停止生命周期收口

- 计算配置保存按所选生成器的公开声明核对模式、精度、求解器、输出和选项；不支持时定位字段、显示可用能力并保留编辑，不追加配置 revision，也不在保存时预构造数学模型。
- 数据绑定和解绑后统一从项目草稿重读状态，列表与版本对话框保持一致；写入成功而回读失败时明确提示，重试只读取，不重复写入。
- 取消信号在权威状态提交后发布；内置 HiGHS 在生成中协作停止，求解进程退出后才收拢资源。取消、超时和租约隔离分别处理，超时不因缺少成功输出误报普通失败；未提供停止扩展的第三方生成器仅在生成前后响应。
- PR #26、#25 已合并。对应云端定向后端、前端逻辑及 Chromium 双路检查通过；主审另在 Docker 独立验证 E 路55项、D 路91项及合并后交集36项通过。同步生成器、Worker、运行时与用户操作说明，帮助中心47章生成通过；不代表全仓全量回归或 `0.15.0` 独立对抗验收完成。

### 2026-10-26 — 全年光储算例互斥退化求解收口

- 电网连接的购售互斥交换乘积因子顺序，只改变 Big-M 内部二元标记的极性，物理可行域、目标和接口方向不变；不修改装配样例、容量、时域、求解精度或600秒测试预算。
- 移除未显示求解收益的额外等式边界传播及其专属测试和一次性 A/B 诊断，保留电池能量递推、SOC 边界与通用互斥；默认全年测试门禁不变。
- 主审独立 Docker 复现：根部 LP 的8759个分数电网二元变量变为0个，原始全年 MIP 在单节点证明目标850051.6 CNY最优；求解器计时约2.46秒。原四项全年测试（六次真实求解）全部通过，连同电池、互斥回归共43项通过，整组265.98秒，生成及适配耗时另计，不将求解耗时冒充完整测试耗时。
- 增加交换因子的二元互补等价性验证，以及真实目录购电、售电、闲置可行／同时购售不可行的求解回归。本项解决当前公开算例的超时，不承诺任意自定义 MILP 的通用提速；`0.15.0`独立实例验收仍未完成。
- 本轮主审 Docker 定向回归合计290项通过、零跳过，覆盖原全年求解、电池规划、目录、装配、降级、架构、NPV与真实Worker财务封存；不是全仓全量或浏览器验收结论。

### 2026-10-26 — 电池容量与功率规划模型收口

- 内置储能改用能量状态递推，初值和 SOC 边界共同引用本次规划容量，不再以未知容量作分母；固定容量和规划容量共用声明式模型，零容量／零功率沿通用互斥降级处理。没有新增默认时长、容量上界或终期 SOC。
- 设备文件契约 `2.2.0` 新增属性组合初值 `initial.expression`，数学贡献 `2.1.0` 封存对应 `initial_ast`；当前目录、模板、编辑器字头和测试同步。方程 AST、设备数据 CSV、快照和结果格式各自保持原版本，不建立旧字头兼容入口。
- 真实 HiGHS 合成用例核对容量、能量、单位及同次主解的建设成本和指定年份维护恢复；此前实现提交云端定向 CI 通过，主审独立 Docker 104 项通过。正式契约和版本同步另做定向验证，不将该证据等同于完整实例验收，`0.15.0` 仍未完成。

### 2026-10-26 — 合法零上界互斥降级修复

- 通用互斥降级在有效上下界证明任一因子恒零时消除恒成立关系，不再拒绝合法零外送，也不产生多余互斥二元变量；其他独立约束保留，非退化互斥继续要求原有非负性与有限上界，不猜 epsilon 或放宽边界。
- 增加零界、操作数顺序、缺失对侧上界及非退化回归，小型真实 HiGHS 求解核对零外送、流量平衡和目标值。主审独立 Docker 定向31项通过；实现提交云端后端99项、浏览器2项及前端逻辑1个文件通过，冷启动与 PostgreSQL 专项跳过。
- 本项不改设备模型或税务规则，不表示电池容量规划、全周期性能及独立案例验收已完成，`0.15.0` 仍在推进中。

### 2026-10-25 — 月份日价格链交付

- 完成十二个自然月分别选择完整日价格曲线、共享来源对象及逐年沿用；按实际运营公历展开，闰日使用二月曲线，常数价格和原样全期序列继续保留。
- 财务三件套使用 `5.0.0`，来源和月份映射随任务冻结；当前生成器／适配器 `5.0.0` 同时保留月份价格与关联维护能力，沿既有逐点计价、税务及现金流路径求解，不建立第二套价格引擎。
- 财务页面支持月份编辑、保存读回及不完整 JSON 的可见错误与修正；补齐价格上传、对象 ID 复制、月份配置与提交诊断的操作说明，同步开发指南当前配套版本。
- 集成提交云端定向验证：后端630项、Chromium107项及前端逻辑6个文件通过，浏览器3项跳过；此前主审独立 Docker 验证公开提交到真实求解和现金流封存通过。该交付不代表全量回归或独立对抗实例验收完成，`0.15.0` 尚未完成；下方仅指导条目保留当时事实。

### 2026-10-25 — 规模关联年度维护链交付

- 完成 ISSUE-06 的输入、引用与冻结、同次优化恢复及页面／导出链：维护清单可组合确定金额、实例规模单位费用及本课题建设成本比例，沿用发生年、币种和逐笔税务身份。快照使用 `5.0.0`。
- 配套生成器与适配器使用 `5.0.0`，维护现金、VAT 与所得税共同消费同一金额表达式，按同次主解恢复年度维护及完整现金流；公开财务评价保持 `2.0.0`，不增加逐笔结果或第二套维护引擎。
- 用户可在原维护清单中填写、保存和重载关联项；结果页与 Excel 使用任务封存的年度金额，后续修改草稿不改变历史任务。同步开发指南及用户示例，清理目标契约和旧配套版本表述。
- 主审 S2 定向 Docker 验证54项通过；S3 云端浏览器23项、前端纯逻辑3个文件通过。本项工程链交付不替代独立对抗实例验收，`0.15.0` 尚未完成；下方仅指导条目保留当时事实。

### 2026-10-25 — 单位装机出力曲线建模

- 新增独立的“单位装机出力（电）”模型，以装机容量kW乘无量纲出力曲线得到逐步电出力，支持固定容量及规划变量接管；原气象驱动光伏保留，用户按数据来源明确选择。侧栏显示序列声明单位。
- 补充曲线准备、上传绑定、容量填写及优化操作说明。定向云端验证后端105项、浏览器11项通过；主审另验设备目录与求解31项通过，并验证公开运行时／适配器将最优100 kW、曲线0.25恢复为25 kW输出。
- 本项不等于完整任务HTTP／Worker端到端或独立实例验收完成，`0.15.0`仍在推进中。

### 2026-10-25 — 月份日价格契约明确（仅指导，待实现）

- 能源价格新增 `monthly_daily`：十二月分别引用完整日曲线，按实际公历逐日采用并逐年沿用；原样全运营期序列仍独立保留。月份规则只由财务格式定义，CSV 继续使用 `1.0.0`。
- 财务三件套目标提升为 `5.0.0`；冻结来源及规则，由 Worker 确定性展开，生成器沿用逐点计价及税务路径。新增能力的内置生成器目标为 `4.1.0`，适配器仍为 `4.0.0`；不额外改变快照顶层和结果格式。此次只修订指导文件，不表示功能或 `0.15.0` 完成。

### 2026-10-25 — 规模关联年度维护契约明确（仅指导，待实现）

- 在原维护清单中明确确定金额与规模属性／实例建设成本比例加项；规模引用兼顾规划变量和固定实例参数，保留发生年、币种与既有税务身份，不新建维护费用引擎。
- 现金、VAT、所得税与同次解恢复使用同一仿射金额，全部接通后才发布生成器能力；目标快照及配套生成器／适配器为 `5.0.0`，公开封存年度结果仍为 `2.0.0`。现有业务实现未改变，不表示 ISSUE-06 或 `0.15.0` 完成。

### 2026-10-25 — `0.15.0` 自然月需量计费链已集成

- D1、D2、D3 分别经 PR #4、#9、#10 合入：独立需量费目录、费率覆盖和计量绑定贯通任务冻结，真实自然月峰与费用参与同一次全周期优化，税务、年度现金流及月账单使用同次解。
- 财务页支持可选的需量费项编辑，绑定页支持显式计量关系；不采用时绑定留空，不产生需量费用。结果页与 Excel 展示同任务封存的月账单及年度需量费，无绑定与零费率分别处理。导出版本与设备摘要取任务快照，不读取当前工作版本；保存、画像切换及重读期间保护尚未提交的编辑。
- D3 最终 Docker CI：后端77项通过、5项跳过；Chromium104项通过、3项跳过，含需量目录、保存／重读／冲突与真实任务账单和 Excel 场景。D2 已通过两年热泵组合的真实求解及月费归集定向验证；这些证据不等于全量回归或独立实例验收完成。
- 同步用户操作、结果解读与开发者说明；下方“待实现／待浏览器验收”条目保留当时状态。周期价格、规模关联维护等工作及独立对抗验收仍待推进，`0.15.0` 尚未完成。

### 2026-10-24 — 前端基本操作回归入口

- 增加 `test:basic`，复用认证、项目导航、画布连线与上传用例，补充计算配置保存后刷新重读及帮助章节访问。
- 计费绑定重载按绑定标识集合断言，不依赖行排序；配置内容按 JSON 值断言，不依赖排版。基础回归不替代财务、求解、导出与并发冲突专项验收。

### 2026-10-24 — 浏览器探索与按需回归分工明确（仅指导）

- Agent 探索新交互并沉淀关键浏览器用例，本地与云端共享脚本及断言；局部改动按需回归，不要求每轮重新探索或全量测试。
- 明确真实无界面浏览器与接口模拟的区别，冒烟结果不代表完整业务验收；保留手动全量入口和专项覆盖边界。
- 本次只同步前端／部署说明及 Agent 指导入口，未改业务代码、宪法或 CI 实现，不代表既有失败用例已修复。

### 2026-10-24 — 自然月需量计费契约定稿（仅指导，待实现）

- 独立需量费目录及计量绑定，不依赖按电量定价；明确真实公历月峰、同次优化、费率覆盖、显式税务范围与月／年同源输出。
- 财务三件套与装配目标为 `4.0.0`，配套 HiGHS 生成器／适配器目标为 `4.0.0`，财务评价封存目标为 `2.0.0`；通用 Bundle、ComputeResult 与快照顶层不机械升版。稳定规范未改变宪法。
- PR #3 只读盘点已合入 `c3bb1e0`；实施按输入冻结、求解封存、用户报告三个切片推进。本次没有实现或测试能力交付，既有浏览器待验收状态保持，`0.15.0` 未完成。

### 2026-10-24 — `0.15.0` 设备成本与计费绑定入口已集成（浏览器验收待统一执行）

- 工作台可显式编辑每个实例的无成本／计入成本归属、财务 driver 与属性／接口的关系，以及独立能源计费点；两节绑定复用同一次草稿修订保存，冲突保留编辑并支持主动重载。
- 支持删除全部设备后明确移除遗留关联并保存空清单，不自动猜测财务归属或计量关系；定向测试已补保存禁用、冲突、读回与空模型清理场景，尚未实际执行。
- PR #2 已复审并合入 `71fb960`。初版 Docker TypeScript/Vite 构建通过，后续最小修正经源码复审；按用户安排，Docker Playwright 留本轮整体完成后统一执行。本次不表示任务计算链、独立实例验收或 `0.15.0` 已完成。

### 2026-10-23 — `0.15.0` 规划配置编辑入口已集成（浏览器验收待统一执行）

- 工作台新增独立规划配置页，编辑目标、设备决策变量、边界及命名约束，复用既有规划 revision 接口与冲突处理，不预置业务参数。
- 保存和主动重载期间禁用编辑；定向浏览器测试增加请求延迟、控件恢复及双标签页错误监控，尚未实际执行。
- PR #1 已复审并合入 `27bf5c9`；主审 Docker TypeScript/Vite 构建通过。按用户安排，本轮 GUI 改动完成后统一执行 Docker Playwright，本次集成不表示浏览器验收、任务提交链或 `0.15.0` 已完成。

### 2026-10-23 — `0.15.0` S1 模板数据来源链收口（已集成，待独立实例复验）

- 设备模型与模板对齐 `2.1.0` 纯技术契约；模板数据输入在创建实例时形成显式来源，此后以实例参数为准，装配不从回执隐式补齐。项目包导入重映射实例数据版本引用。
- 侧栏可编辑常量、重复、全期和预测来源；加载失败明确提示。实例改名保留当前参数、连接与布局，不重新应用模板输入；创建后读回失败时先重载再编辑。
- Docker 定向后端45项通过；补强重命名回归后 S1 专项8项通过。真实 `_2` 模型保存及基础 ID 核对、模板预测来源创建与目标确认后提交均已验证；Docker Chromium 4项与前端构建通过，trace 保留在测试产物中。
- 主审修正 `7427e32` 随 S1 合入主线，下一步由模拟用户在更新基线上独立浏览器复验；不代表 `0.15.0` 或后续计费、维护切片完成。

### 2026-10-23 — `0.15.0` S0 财务入口修复已集成

- 财务画像列表与登记请求对齐公开路由，反向代理保留请求端口，修复非标准端口部署的重定向断流。
- 删除项目预检对旧财务基准审计的重复阻断；评价参数仍在实际提交计算时校验、记录确认并冻结，不新增第二次确认操作。
- 主审复审并集成实现 `80475c1`；开发侧 Docker 定向后端137项、非标准端口财务入口 Playwright 2项通过。独立实例验收将在集成基线上复验，不能以旧基线报告代替；设备模型契约及后续计费、维护能力仍待推进，`0.15.0` 未完成。

### 2026-10-22 — `0.14.5` 税务用户链与退出审计完成（已集成）

- A–D 已完成并集成至主线 `d5ad97f`：预测按求解依赖分流；财务三件套 `3.0.0` 固定显式税务规则；生成器 `3.4.0` 与适配器 `3.0.0` 在同次全周期求解中形成税后目标、税额及完整现金流，页面和 Excel 消费同任务封存事实。删除缺税务字段旧封存的静默兼容。
- 财务页面接通画像登记／引用、项目覆盖与有效配置展示，失败保留编辑；补齐用户操作和结果解读说明，修正“尚未提供税后规划”的过期表述。
- 最终隔离 Docker Playwright 10/10 通过：非零 VAT／所得税、退款确认与到账、独立手算税后 NPV、Excel 单元格对账、历史任务不变、无结果禁导出及保存错误；真实任务44／快照44成功。主审当前源码 Docker 导出／展示／包用例16项通过，A–C 复用逐片源码复审及独立真实求解证据，不重复全仓测试。
- 退出范围保留生成器明确能力边界：无有限界的负荷计费端口尚不支持精确税务，部分可变正残值及可选建设正固定费限制未解除。既存双进程空库初始化竞态未修改，最终浏览器环境为单 API 进程；本次不声称上述限制已修复。
- `0.14.5` 开发里程碑完成，Roadmap 移除该节；下一目标 `0.15.0`，本次不启动实例开发、不正式发布产品版本、不创建标签或推送。

### 2026-10-21 — `0.14.5` C3 税务提交闭环复审通过（待集成）

- 复审执行分支 `547d5e7`：提交用同一次解析的生成器能力判断税则／抵扣池支持，替代非空一律拒绝；不支持项继续返回007，原跨输入诊断保持。含税则HTTP提交经真实HiGHS与生产适配器封存同任务财务评价。
- Docker独立逐项撤去五个财务能力标记，均得到对应007；相同能力换生成器名称仍放行。复用执行者任务／Worker35项及财务／引用54项证据；本轮HTTP链为零交易案例，非零税额数学沿C2已验证，页面与下载一致性留最终验收。
- 进入D用户链路及最终Docker Playwright；当前仅后端闭环通过，实现尚未合入主线，`0.14.5` 未完成。

### 2026-10-21 — `0.14.5` C2 同次解财务输出复审通过（待集成）

- 复审执行分支 `e0749fb`、`40c6380`、`049d7ef`：生成器 `3.4.0` 与唯一配套适配器 `3.0.0` 接通同次解财务事实和版本化封存评价，application不再重建现金流；公开字段和金额形态按正式契约发布，删除旧版双轨及新增的内部重复校验。
- Docker独立真实求解确认退款确认月的期末留抵正确扣除确认款，公开与封存金额均为字符串。复用执行者事实／适配器、真实封存及身份／事务邻接证据，未重复全仓或Playwright。实现尚未合入主线，`0.14.5` 未完成。
- 明确下一步提交能力判断使用所选生成器已有描述符；本次尚未解除非空税则／池的提交限制，用户链路与最终浏览器验收仍待完成。

### 2026-10-21 — 同次解财务输出契约定稿（仅指导）

- 明确生成器声明、适配器恢复与封存评价的单一事实链；完整税后现金流和税务明细由同次模型与主解给出，application不再重建现金流或税务算法。
- 目标配套生成器／适配器为 `3.4.0`／`3.0.0`；封存评价块显式版本化，通用Bundle、ComputeResult顶层、快照及计算配置不变。尚未实现该输出协议，提交限制及最终浏览器验收安排保持，`0.14.5` 未完成。

### 2026-10-21 — `0.14.5` C1d 所得税同次优化复审通过（待集成）

- 执行分支 `03763b8`、`6f167c1`、`b2876c6`、`8cfc300` 已复审：生成器 `3.3.0` 将所得税、直线折旧与精确亏损结转加入同次求解；含税／净额等价输入保留同一税基与税后 NPV，未形成资产不因残值产生虚构所得。
- 核对实现和独立手算，Docker 独立反例确认零建设残值场景 NPV 从错误的 −4.1279 恢复为0，先前销售及运维税基反例保持正确；复用执行者所得税／VAT／NPV定向37项通过证据。未重复全仓或 Playwright。
- 静态合法正残值受支持；固定正残值下无法由当前边界证明有效的可变资产配置明确拒绝，不强制建设。实现尚未合入主线；提交007保持，税务业务输出及封存评价接线尚未完成，`0.14.5` 未完成。

### 2026-10-21 — `0.14.5` C1c 增值税建模复审通过（待集成）

- 复审执行分支 `e0e2835`、`6e7563a`、`5a93aa3`：生成器 `3.2.0` 纳入月度增值税、共享留抵与明确退款；现金按实际含税收付，维护付款的拆税不随财务文件价格口径改变，既有设备的抵扣与实际增量费用范围一致。
- 核对修正差异和独立手算测试，复用执行者 Docker VAT 10项、NPV／适配器29项与提交拒绝6项通过证据；真实解经生产适配器恢复，无测试专用补列。未重复全仓或 Playwright。
- 分支尚未集成，非空税则／池提交限制保持；所得税及同次解税务结果尚未交付，`0.14.5` 未完成。

### 2026-10-21 — `0.14.5` C1b 全周期 NPV 目标复审通过（待集成）

- 复审执行分支 `d472cd9`、`b7623d0`：显式 NPV 目标按建设付款、逐年运行收支及维护发生年构建；生成器升 `3.1.0`，适配器仍 `2.0.0`，非空税则或抵扣池继续在提交时拒绝。
- 核实合法装配签发、非零配置的独立现金流折现与费用各计一次，复用 Docker 新目标12项、直接邻接58项及税则／池拒绝证据；未重复全仓或 Playwright。分支尚未合入主线，尚无已放行的税务求解，`0.14.5` 未完成。
- 同步使用者生成器引用示例，并明确年度费用的进项确认月及月结算现金归年，作为后续 VAT 建模指导；本次未实现 VAT 关系。

### 2026-10-21 — `0.14.5` C1a 评价输入接线复审通过（待集成）

- 执行分支 `6d3e79d`、`2a32f97` 已复审：评价值对象归财务模块公开门面，从任务冻结块独立传到生成器与各预测求解轮次；完整运营时域取确认年限，生成器引用统一 `3.0.0`，未改变结果适配协议。同步使用者指南引用示例。
- 复用 Docker 项目模型 28 项、相关定向 78 项、评价解析 77 项与非空税则拒绝 3 项通过证据，并检查实际调用与最终差异；未重复全仓或 Playwright。分支尚未合入主线，税务求解及 `0.14.5` 未完成。
- 指导文件补齐显式全周期 NPV 目标入口及生成职责，后续实现沿现有财务规则和评价确认构建现金流，不增加财务输入字段；本次未实现该目标。

### 2026-10-20 — 评价确认独立直传（用户批准的指导修订）

- 宪法升为 `1.16.0`：生成器独立接收已冻结评价确认；运行步序列与付款、年度维护等财务时点保持分离，删除固定“五项输入”的限制，不新增用户填写项或外层输入包装。
- 同步架构、公共契约及模块入口，生成器目标引用升为 `3.0.0`；HTTP 评价字段、快照与财务文件格式不变。本次未修改实现，税后求解与 `0.14.5` 尚未完成。

### 2026-10-20 — 生成器税务表达边界对齐（仅指导）

- 删除生成器指南中“内部二进制变量仅用于互斥”的旧限制，与既有财务规则要求的精确分段关系及跨期余额保持一致；上下界仍由业务参数和变量边界推导，不扩展一般非线性求解能力。
- 本次仅澄清指导，不表示税后目标、同次解评价或 `0.14.5` 已完成。

### 2026-10-20 — 财务三件套税务契约定稿（仅指导）

- 财务格式目标统一为 `3.0.0`：计算规则与展示税目分离，明确共享抵扣池、项目参数覆盖、建设确认时点、逐项维护与所得税／增值税独立处理；保留完整运营费用与可抵进项派生的计税基础。
- 本次只提交正式指导与索引同步。B1 解析、合并与消费者迁移待实现，税后优化和 `0.14.5` 尚未完成；未执行 Playwright。

### 2026-10-20 — `0.14.5` B0 财务纯计算基础（代码复审并集成）

- 集成 `302fa9b`、`153d386`：公开金额拆分、单期增值税抵扣／退税扣减、亏损使用／到期核销、所得税与直线折旧纯函数及不可变结果；保留交易符号和计算精度，不重复校验可信输入，声明退税超额明确失败。
- 复审核对实现与手算测试，复用 Docker 定向 69 项及静态检查通过的证据；未重复全仓或 Playwright。税务文件契约、生成器约束、税后目标及页面导出仍未接通，本条不表示税后优化或 `0.14.5` 完成；未推送。

### 2026-10-20 — 税务纯计算口径澄清（仅指导）

- 明确拆价保留交易符号，已声明退税不得因余额不足被静默截小；B0 实现仍在收口复审，尚未集成，不表示税务优化已交付。

### 2026-10-20 — 税务纯计算边界确认（仅契约指导）

- 明确财务模块中金额拆分、抵扣余额、亏损使用／到期、折旧与所得税的纯计算语义，以及无展示舍入、显式输入和同次优化职责。候选关系经反例与输入变化复核后，先实施这一有限计算基础；税务文件扩展与优化接线尚未交付。

### 2026-10-20 — `0.14.5` A2 预测依赖分流（代码复审并集成）

- 集成 `4a83c2d` 至 `eb9d37e`：计算配置统一 `2.0.0`，保存入口解析预测算法并校验其参数；提交按依赖确定收敛配置适用性，独立预测只生成一次，耦合预测逐轮完整求解并记录算法给出的无量纲收敛量。移除旧数量分流与目录缺席降级路径。
- 复审核对真实求解第 7 轮提前收敛、上限未收敛、混合独立目标仅调用一次、多轮事务回滚及无目录／无预测边界。复用 Docker 预测 34 项、相关邻接及最终边界 13 项通过的证据，未重复全仓。
- 预测实现已集成；按用户安排，浏览器最终验收留到整体税务调整完成后统一执行。税务 B–D 尚未实现，`0.14.5` 未完成，未推送。

### 2026-10-20 — 耦合预测收敛接口确认（仅契约指导）

- 耦合算法公开计算相邻两轮的无量纲收敛量，多个耦合目标共用阈值并逐目标记录证据；尺度由算法规则决定，不统一增加参数。明确参数输入校验、精确版本固定与独立序列复用。本次只修订指导，A2 实现尚未完成。

### 2026-10-20 — `0.14.5` A1 预测依赖声明（已复审）

- 合入 `2d2df96`：预测描述符新增必填布尔 `depends_on_solve_result`，naive 显式独立，合成耦合 provider 显式依赖求解结果；目录快照保留该声明。提交与 Worker 分流尚未迁移。
- Docker 定向预测测试 12 项通过，相关三文件 ruff check 通过，全期测试收集 11 项；复审核对三文件差异和全部描述符构造点，复用上述验证，未重复运行全仓。预测批次及 `0.14.5` 尚未完成。

### 2026-10-19 — 预测依赖公开声明确认（仅契约指导）

- 明确预测描述符必填 `depends_on_solve_result`，各 provider 显式声明独立或耦合；上一轮输入复用只读 `ComputeResult.outputs`，首轮为 `None`，初始参数沿用算法 `parameters`。本次未改代码，首个依赖声明切片待实现。

### 2026-10-19 — 建立 `0.14.5` 开发计划（仅计划与文档）

- 将已裁决的税务嵌入和预测依赖分流从 `0.15.0` 前置为独立收敛版本 `0.14.5`，划分预测、税务输入、税后求解和用户链路四项；下一阶段仍为 `0.15.0` Provider 扩展验收。
- 最新完成里程碑保持 `0.14.0`，正式产品元数据保持 `0.1.0`；本条不表示功能交付或版本发布。

### 2026-10-19 — 预测依赖分类纠正（仅文档）

- 恢复独立预测与耦合预测两类流程：序列可在求解前确定时直接生成，序列随计算结果变化时执行预测—求解迭代；流程按依赖关系选择，与目标数量无关。
- 纠正上一轮取消全部外层循环和删除 `convergence` 的指导错误，目标计算配置 `2.0.0` 保留该字段并按耦合依赖使用；同步架构、领域、应用、生成器与 Roadmap。代码、Schema 和当前页面保持不变。

### 2026-10-19 — 财务边界与预测简化指导同步（仅文档）

- 架构与模块地图补齐财务规则进入生成器的路径，财务指南统一为项目现金流及基本指标，移除折旧仅属后评价、资本金与 LCOE 混入当前范围的旧表述；评价使用同次解的封存事实。
- 预测目标改为求解前生成完整运营序列，删除按目标数量触发阶段二的目标规则；计算配置目标 `2.0.0` 移除 `convergence`。Schema、程序和页面迁移列入 Roadmap，使用者指南保留当前版本操作事实；历史验收日志不改写。本次没有修改代码或测试。
- 旧财务模型 F1–F6 实施计划及对应首轮审查已归档。

### 2026-10-19 — 税务指导措辞收敛（仅文档）

- 将税务目标、三类计算关系、增值税收付款及模块职责改为直接执行要求，删去重复免责、未选方案铺陈和实现方式争论。业务裁决、现有格式及生产代码保持不变。

### 2026-10-19 — 嵌入式税务计算指导修订（仅文档）

- 按用户裁决采用税务参与同一次优化的方案，宪法 §4.6 与财务、生成器及计算边界同步；财务模块集中定义税后 NPV、可预合并系数／当期关系／跨期余额，以及增值税的含税收付款与留抵口径，不恢复已撤回的通用财务语言和 Schema。
- 明确已知税率乘决策量不是二次项，分段与跨期关系按生成器能力精确表达，不指定二元变量或 Big-M 的实现。现有财务文件仍仅登记税目，使用者指南明确税后能力尚未交付；Roadmap 记录待实现范围，本次未改生产代码或测试，不宣称税后求解完成。

### 2026-10-18 — 项目模型与项目包主线集成收口（已复审）

- 合并项目模型消费与项目包模型依赖两切片，同时保留主线 CSV 来源声明预检及独立曲线展示修复；同步两处预检测试调用，显式传入项目模型文档集合，不增加兼容分支或内部校验。
- Codex 在 Docker 中复现旧测试调用的参数错位错误；修后来源声明、任务配置预检、项目模型消费和项目包模型依赖四文件共 80 项通过。未改动已验收的前端逻辑，复用切片浏览器证据，不重复运行全仓；`0.15.0` 其余扩展验收仍按 Roadmap 推进。

### 2026-10-18 — CSV 来源声明预检与 GUI 提交修复（已复审）

- 预检与装配复用公开的来源声明纯解析，合法数据序列声明不再误报为数值单位错误；保留畸形声明拒绝、未知参数及常量值域规则，不新增内部文件复核。
- 外部 CSV 验收核对真实序列身份、全年负荷、购电量及封存现金流；后续真实浏览器完成上传、任务中心提交与 Worker 求解，来源绑定等外围准备经公开 API，不宣称全流程均为 GUI 操作。Docker 定向后端 50 项通过、GUI 提交一项先红后绿；Codex 复核改动和原始证据，已合入主线，不表示 `0.15.0` 整体完成。

### 2026-10-18 — 结果计算步曲线独立展示修复（已复审）

- 结果页已有计算步序列时，不再因指标摘要合法缺席而隐藏曲线；加载、合法缺席、读取失败与显式重试按曲线自身状态展示，任务切换清除旧曲线并按所选任务恢复。不修改求解载荷，不伪造指标摘要。
- Docker 浏览器先红后绿，真实求解、曲线身份/单位/计算步、失败重试、慢读取、合法缺席及任务切换相关四项通过。Codex 复核实际变更与原始日志，修复已合入主线；不表示 `0.15.0` 整体完成，正式产品版本不变。

### 2026-10-18 — `0.15.0` 项目包携带并映射项目已保存模型（已复审）

- 项目包格式主版本 `2.0.0` → `3.0.0`：新增 `files.models`，携带草稿与包内全部历史版本内容精确引用的项目模型规范文本（当前草稿已不引用、仅被历史版本引用的同样携带），条目按来源编号升序；导入按来源基础 ID 经正式保存路径重建本项目模型资产（新编号、新行 id），并把草稿与历史版本内容里的模型引用与设备类型串映射为新 ID，源项目行身份不复用。
- 修复导入副本消费源项目模型行：此前包只带引用不带模型本体，副本与源项目共享模型行（跨项目身份泄漏，源项目删除模型即断链）。携带集合与引用集合必须恰好相等，引用未携带或多携带未引用模型均拒绝导入（标准错误信封 `params.reasons`）；引用行缺失时导出明确拒绝，不静默丢弃。
- 模型正文的正式校验只在确认导入时由正式保存路径执行一次，提案阶段只校验依赖携带关系与消费结构（清单 `files`/`files.models`、内容 `project_models` 引用、携带模型文本能否解码为带 `device` 节的对象、内容 `model` 节对象/`devices`/`connections` 列表/条目对象）：结构非法一律给可定位 4xx 诊断，不静默归一、不落 500；内容 `model` 节按平台内容骨架要求存在（消费端按存在直接读取，字段缺席与显式 `null` 同等拒绝）；内容消费结构校验先于历史配置依赖等其他内容消费者执行。携带模型文本仅结构可消费但正文非法时，由确认导入的权威保存路径拒绝并整体回滚（无新项目与模型行、提案不进入已应用状态）。模型回执与模板来源标签不随包携带（重建时重新生成、来源记为 `direct_yaml`），冻结证据原文不改写。项目包契约、文件格式标准与格式变更决策记录同步。
- 澄清既有保存路径语义（复审发现 D，不改行为）：保存/删除模型把草稿引用重建为当前清单完整快照，因此恢复旧版本之后任一次保存/删除会让清单中的既有资产一并回到选择器与消费边界（当前没有独立的启用/停用清单资产入口）；该语义在代码注释、开发者指南与使用者指南记录，并由新增回归用例锚定。
- **Docker 证据**：后端先红后绿回归 25 项（导出携带、断链拒绝导出、导入重建与引用映射、编号空号不产生双后缀、依赖缺失/多余/旧主版本拒绝，7 例模型相关结构非法与 12 例内容消费结构非法〔含显式 `null` 与字段缺席绕过〕逐例先红后绿〔其中 1 例草稿内容形状已由前轮边界修正覆盖〕，携带模型正文非法在确认导入拒绝并回滚），邻接 10 个文件 139 项通过、5 项既有跳过；真实浏览器 Playwright 项目包导入 7 项通过，含新增“项目已保存模型随包导入，副本画布消费副本自己的模型”（副本画布节点类型为副本新身份、端口与参数节来自副本模型 schema、恢复默认值取到副本模型默认 `10` 并真实写草稿）。
- **版本进展**：项目包模型依赖切片完成，Roadmap 移除该项；模型库安装路径与目标格式对齐仍待推进，不宣布 `0.15.0` 整体完成。

### 2026-10-18 — `0.15.0` 项目已保存模型消费链（已复审）

- 修复“项目已保存模型有列表却无法进入画布”的断点：选择器、建模命令边界、装配闸门与任务冻结统一按当前草稿或所选版本内容声明的项目模型精确引用解析，不再把项目模型清单表当作消费来源。恢复历史版本后，恢复点之后保存的模型不再进入选择器与命令边界；历史任务仍只读自身冻结快照。
- 选择器沿用公开目录并叠加当前项目模型（同 ID 以项目模型为准），其他项目不可见、跨项目引用当场拒绝；已保存模型只做读取与结构还原，不重跑 schema/方程校验，未引入模型库、全局注册、热加载或第二权威源。保存后如何选择、项目可见范围与版本恢复后的表现已同步使用者与开发者指南。
- Docker 定向回归：项目模型消费用例 4 项通过（含“恢复不含该模型的历史版本后引用随之消失”回归，先红后绿），邻接 14 文件 366 项通过；真实浏览器全链路验收在干净库连续两次通过，逐时序列、年购电、运维与建设总额、封存目标与公开事实手算一致。
- **版本进展**：本片补齐项目内直接保存模型的最小消费链，模型库安装路径与目标格式对齐尚待推进；不宣布 `0.15.0` 整体完成，正式产品元数据不变。

### 2026-10-18 — `0.15.0` 外部设备 YAML 首条消费链验收（已复审）

- 设备候选集合入口拒绝跨文件重复稳定 ID，返回定位两文件的配置诊断；沿用完整候选成功后才发布的注册逻辑，失败不替换已有有效集合。不新增内部完整性复核或摘要校验。
- 外部设备样例以只读挂载进入现有扫描目录的新子目录，不修改内置设备、生产 Compose、GUI 或通用运行时。真实浏览器完成选择器、拖放、参数及连线，再经装配、任务快照和真实 Worker 求解；封存身份与逐步序列证明界面输入的 40 kW 确实生效。
- 特殊挂载验收使用复用默认配置的独立 Playwright 配置，不污染标准部署套件，也不以缺设备时跳过代替失败。Docker 证据：重复 ID 回归先红后绿，设备目录定向及邻接共 91 项通过；默认测试收集不含该规格、专用配置恰一项，专用浏览器实测通过。Codex 复核实际变更及原始日志，未重复运行全仓。
- **版本进展**：本片验证现有设备格式 `2.0.0` 的外部内容路径，目标 `2.1.0` 尚待对齐；不宣布目标格式或 `0.15.0` 整体完成。设备数据及其他扩展类别继续按 Roadmap 推进，正式产品元数据不变。

### 2026-10-18 — `0.14.0` 最终复审完成

- 前端严格契约与 feature 边界收口通过复审：认证、任务与配置、项目及依赖家族、模板、结果和导出消费公开入口与真实 DTO；移除已确认的响应猜测、假资源、业务缓存和错误空数据降级，保留真实缺席状态与用户输入校验。
- 最后补齐财务页面精确浏览器验收：真实无解/未回收与售热正收益场景，分别将 NPV、IRR、静态和动态回收期的值、单位、状态、口径及年度现金流与同任务封存事实逐项对应。正收益场景两种回收期分别为约 2.358 年与 2.580 年，不混用字段；既有真实 Excel 下载与封存事实精确比对证据继续有效。
- 旧 IRR 测试按现行契约修正：无指标摘要时独立封存卡仍显示真实状态，无财务块时不伪造状态；不为恢复重复卡片拼接不相容的求解器指标、不改生产逻辑。两笔测试提交 `4e2b684`、`8995b04` 经复审合入主线。
- 验证按风险分批复用：最后四项财务/缺席浏览器用例通过，修正后的 IRR 规格两项另行通过；结合此前登录至导出、项目版本/恢复、桌面/移动、中英文与中文帮助中心的 Docker 验收，退出条件已满足。没有宣称全仓测试或全部浏览器规格在同一次运行中通过；发布候选全量验证仍按 Roadmap 执行。
- **版本进展**：`0.14.0` 开发里程碑完成，Roadmap 移除该节，下一目标为 `0.15.0` Provider 扩展验收；正式产品元数据仍为 `0.1.0`，本次不发布镜像版本或 Git 标签。

### 2026-10-17 — `0.14.0` 账号命名空间创建边界收口（已复审）

- 注册、OIDC、内置管理员种子和默认操作者创建入口复用 identity 公开分配函数，在建号时确定命名空间；模板创建只读取账号已有值，不再补配或修改用户。
- 删除晚分配模块及模板前向层，移除其全局回滚、跨模块 ORM 和 SAVEPOINT 重试路径；相应旧补配测试改为真实建号、种子幂等及不可变用户记录的模板用例测试。删除内容保留在 Git 历史中可追溯。
- Docker 定向回归 73 项通过。既有开发库中的空命名空间账号不自动迁移、回填或删除；本批不操作运行数据。`0.14.0` 整体退出仍待最终审计。

### 2026-10-17 — `0.14.0` 单位错误与导入摘要精简（已复审）

- 装配单位换算只捕获明确的单位业务错误，意外程序错误正常上浮；删除规划诊断读取可信参数时的多余防御分支。
- 项目导入提案删除冗余完整性宣称，保留真实 ZIP/manifest 输入校验与暂存对象信息。
- Docker 定向证据：装配及规划表达式 29 项通过，导入 HTTP 回归 1 项通过。命名空间事务修改尚未通过复审，不包含在本批完成范围。

### 2026-10-17 — `0.14.0` 模板响应契约与在线校验修正（已复审）

- 项目建模与现有自定义模板页面直接消费类型化响应，移除伪造版本、修订、对象身份、回执计数与诊断默认值；页面统一使用 feature 公开入口，保留用户表单校验、动态输入解释及真实诊断。
- 修复自定义模板编辑器的原始 YAML 校验请求无法到达后端的问题，未保存草稿可直接校验而不落盘，已有精确 revision 校验保持不变。
- Docker 定向验证：模板 API 全文件 22 项通过；新打包 mapper 测试日志 107 条检查通过。受影响 GUI 的版本值、非法 YAML 诊断与输入保留、合法 YAML 恢复流程另有前轮浏览器通过记录；本轮仅同步测试，未重复运行浏览器。本批通过不表示 `0.14.0` 已完成退出审计。

### 2026-10-17 — `0.14.0` 项目边界、草稿命令传输与依赖家族前端架构收口（已复审）

- 项目、项目版本、项目导入、建模、数据集与配置初值归入各自独立 feature，页面及工作台全面消费 feature 公开入口；从聚合器 `api/client.ts` 彻底删除已迁移的业务重复实现与 `api.tasks`。草稿语义命令传输统一由 `features/projects` 公开拥有，`saveWorkingInputs` 归入 `features/tasks` 公开入口，`applyScheme` 归入 `features/project-versions` 公开入口。
- 收敛内部多余校验与编造字段：消除草稿修订返回值的多余内部检查与草稿命令前置重复核算，直接消费后端返回的真实修订号与 409 冲突；草稿模型节直读服务端真实修订号与名键端点设备/连接，保留真实空数组；设备类型注册表严格对齐后端 `selector.py`（必填字符串 `schema_version`，真实端口与参数字段），移除前端自编造的 `is_load/capabilities/model_method/stateful/version` 与废弃参数元数据；删除未使用的兼容导出，数据集创建直接消费权威 `{ dataset }` 信封。
- Docker 验证：集成 `tsc -b && vite build` 编译通过（302 modules）；7 套纯 Node 定向契约/映射测试共 234 项检查全部通过；13 个 Playwright 浏览器规格文件共 31 项真实用例通过（1 项后续切片用例正常跳过）。
- 复审修正：设备格式版本直接采用服务端值；接口类型明确为 `in/out/bidirectional/predefined/blind`，仅前三类生成连接句柄，不把预定义输入或内部接口伪装为输出。修正后 Docker 构建通过，草稿命令与接口投影定向检查 32 项通过，真实浏览器连接、改名及重载用例 1 项通过。本批通过不等于 `0.14.0` 已完成退出审计。

### 2026-10-17 — `0.14.0` 认证与管理前端边界收口（已复审）

- 认证、账号管理、存储健康与审计请求迁入各自 feature，实际消费者走公开入口，删除旧聚合器委托和跨 feature 内部导入。用户模型只保留后端真实字段，移除虚构语言/时区/创建时间及列表、计数、健康默认值；管理界面保留启用/停用/锁定三态与中英文操作反馈，权限仍由后端裁定。
- 集成第1、2批时保留任务与配置的新入口，并补齐退出失败的可见提示：失败不清除会话或跳转，重试成功才退出。Docker 集成构建通过，认证/管理 60 项、证据收集 16 项、错误信封 16 项定向检查通过；复用该切片已有 14 项浏览器证据，新增退出失败→保留会话→重试成功的隔离 Chromium 验收通过。没有重跑无关全量；第3批及最终审计仍待完成。

### 2026-10-16 — `0.14.0` 任务、计算配置与校验前端边界收口（已复审）

- 任务、计算配置与校验请求/DTO/纯映射归入各自 feature，页面及工作台改走公开入口；删除相应旧聚合器委托。任务可空幂等键、进度尝试号和更新时间保留原值，诊断不再伪造当前时间；删除配置响应重复校验和新增的内部证据一致性守卫。工作输入暂存仍复用原有跨业务草稿命令通道，未重复实现。
- 同步既有证据收集与错误信封测试到公开入口及真实任务响应形状；C2/C3 使用同一路由阶段切换注入，保留原任务身份、迟到响应与错误断言。复用 Docker 构建、68 项 mapper 检查、两组各 16 项定向测试和相关浏览器证据；任务选择/配置合跑曾有等待超时，聚焦重跑通过，保留披露，不记为全套一次全绿。本条只接收第1批，不表示 `0.14.0` 完成。

### 2026-10-16 — `0.14.0` 结果与导出契约/依赖边界收口

- 接续结果/导出任务身份修正：结果、评估、选择、逐时与导出请求按唯一 DTO 消费并归入 feature；通用 HTTP、会话、下载辅助独立到 shared，成功正文不再兼容解包旧信封。页面经 feature 公开入口读取，评估→报告导出由 application 编排，消除 HTTP 客户端与 feature 循环依赖及跨 feature 内部调用；不增加缓存、注册表或内部响应验证器。
- 去掉必填身份、维度、下载 token/文件名的猜测与默认值；无证据的包 ID 保留 null，指标缺席保留 null。评估历史读取失败不再吞成空列表；财务评价/缺席说明独立于指标摘要展示，不以伪造空指标维持界面。所选任务、缺评估先引导评估、原始报告语言与合法逐时缺席语义保持。
- Docker 验证：五组定向检查 51 项通过；实际依赖图 11 个运行时模块无环；tsc/vite 构建通过。浏览器中英 Excel、显式重评估后导出、评估读取失败（含结果页错误与恢复）三项通过；去掉空指标默认值后财务缺席两项先红，解开显示条件后两项通过；认证/改密/退出/会话失效通过。未重跑无关全量；原 C2/C3 切换用例及其他业务族契约收敛仍待后续处理，本条不表示 0.14 完成。

### 2026-10-16 — `0.14.0` 结果/导出任务身份显式化与模块级业务缓存删除（待复审）

- 删 `pkgTaskCache`/`resultBodyCache` 两个模块级业务缓存：`ExcelExportInput.task_id` 改为前端调用方必填（HTTP POST 体不变），由结果页/导出页所选任务（与所选证据同源）显式传入，评估按该任务真实读取，不再要求无关 `tasks.get` 预热；`hourly()` 按显式任务 id 直接重读（多一次诚实 GET，不跨方法复用）。`downloadSessions` 保留为临时下载句柄登记，未迁入 Context、未加 TTL。返回形状、任务选择/草稿/新建任务、缺评估引导、无结果不可导出语义不变；未加单例、注册表、TTL、形状验证器与客户端重构。
- 证据：`tsc+vite` 构建通过；`export_no_implicit_assessment` 18 项全过（新任务无预热可导出、双任务各自评估路径与请求体精确、空历史零写、失败透传零写、零隐式创建）；r7 A（含新增“评估读取路径即所选任务 id”断言）/B 通过；r4 首用例、financial-absence A/B、excel-export-lang（双页导出/原文/缺省中文）通过。r4 切换用例已收窄注入到任务上下文查询并等待定向失败响应后断言，修正后 3/3 通过；共享 oneOf/asList 逐族迁移是下一片，不在本片。本条不表示 0.14 完成，切片待 Codex 复审。

### 2026-10-16 — `0.14.0` 载能开放身份收口（已复审）

- Codex 复审 `6d63314` → `d7f102d`，确认真实 electricity 连线与改名路径、开放载能身份、类型化端口直接派生及未知载能原值展示，已合入主线；复用 Docker 定向浏览器、编译模块往返及构建证据，未重复运行无关套件。以下保留提交时记录，`0.14.0` 尚未完成。

- 同一切片后续修正：注册表映射改按类型化端口值直接去重派生载能（删去临时的 `unknown` 回铸与值过滤）；载能类型改为开放字符串（公开契约非枚举，见 device-model 载能形与 assembly 数量映射），删去句柄解析的固定成员拒绝（`water:out:<实名>` 等不再回 null），方向保持 in/out 封闭语义；未知载能展示真实 ID（文案/颜色表只做展示回退，不做准入）。未加别名、归一化、默认端口、新注册表与形状复核；后端/宪法未动。
- 证据：真实编译模块的 Docker 往返断言通过（electricity/water/data/开放名精确保留、方向仍拒、草稿连接开放载能解析、标签有键或 null）；真实 electricity 连接→改名→重载浏览器用例仍绿；`tsc+vite` 构建通过。未重跑无关套件。本条不表示 0.14 完成，切片待 Codex 复审。

### 2026-10-16 — `0.14.0` 电力载能身份与注册表面板映射收口（待复审）

- 前端载能与注册表 descriptor 对齐为同一身份：`EnergyCarrier` 的 `electric` 改为真实 `electricity`（句柄/解析/连线兼容/颜色/样式类同步），不设 electric→electricity 兼容别名；注册表映射改按公开 DTO 实形（`names.{zh-CN,en-US}` 字典取名，`ports[].energy_carrier` 按声明顺序去重派生载能），不再读不存在的 `name_zh/name_en/energy_carriers` 平铺字段。改名前旧行为：设备面板 10 项全空（名/载能读不到）、电气连接手势静默丢失、已连接设备改名重建连接报 400。后端载能契约未动（本就是权威），未新增校验、注册表与兼容分支。
- 证据：新增 `model-electricity-carrier.spec.ts`（真实 GUI 拖电网/电负荷→连 electricity 接口 PUT 200→改名 PUT 200→服务端草稿 `electricity_import→electricity_in` 与新名→重载读回一致、零错误噪声）；旧代码下红（全面：面板空；仅载能回退时连接手势 30s 无请求）；`model-load-state` 5 通过（共享解析热路回归）；`auth-navigation-model` 场景 3 通过（顺手补起始年必填与 electricity 句柄类名、明确计算配置 404 噪声计数，不弱化生产要求）。`tsc+vite` 构建通过。本条不表示 0.14 完成，切片待 Codex 复审。

### 2026-10-16 — `0.14.0` 工作台项目摘要归属收口（已复审）

- Codex 复审 `ef32fcd`，确认项目归属由 Provider 挂载边界隔离、同实例刷新仅发布最新请求状态，已合入主线。复用本片 Docker 定向浏览器、重复运行及构建证据，未重复跑全量；`0.14.0` 尚未完成。以下保留提交时的验收记录。

- 归属提到 `WorkbenchProvider` 自身：`:id` 切换即按 `projectId` 键控重挂整个工作台（摘要/版本/任务选择随新实例重读，旧实例在途读回包无法发布到新项目，与画布键控同一所有权）；删去因此冗余的“项目切换重解持久化选择” effect（挂载初始化器已按新键读取）。同实例内并发摘要重读（挂载双读、任务载入后刷新等）以后发起者为准，迟到回包不再覆盖更新的发布（含 loading/error 位），被超越者仍如实返回错误给调用方（调用方自有飞行检查决定）。项目内刷新、失败可见、显式重试与任务选择→草稿→新建任务语义不变；未新增请求管理器、缓存、校验或字段检查。
- 证据：生命周期回归扩展工作台摘要断言（A 三次读取挂起→同树切 B→画布 B 节点 + 头部标题为 B 且 A 名不出现→放行三个 A 旧响应 200→标题仍为 B、A 名仍不出现、画布与已保存不变、无报错）；旧代码下新增断言红（放行后标题变回 A 名，30s 等不到 B），新代码下 `model-load-state.spec.ts` 5 通过（生命周期 3 次重复稳定）；`data-project-d3`（主体失败/重试）与 `data-versions-d2`（版本失败/恢复）邻接通过；`tsc+vite` 构建通过。工作台内无跨项目切换 UI，用例以路由自身支持的同树 `:id` 切换驱动真实挂载生命周期，未新增产品特性。electric 口改名 400 与 UI 建项目起始年既有用例失败仍是主线既有问题，本片未动。本条不表示 0.14 完成，切片待 Codex 复审。

### 2026-10-16 — `0.14.0` 模型页项目生命周期归属收口（已复审）

- Codex 最终复审 `b9c2e42` → `5aef345` → `d50741b` → `0bbe404`，模型页读取、刷新、重试与项目隔离整组通过并合入主线；复用五个定向浏览器场景、开发模式 StrictMode 冒烟及构建证据，未重跑全量。以下保留分轮验收记录；父级工作台摘要的跨项目迟到响应问题另片处理，`0.14.0` 尚未完成。

- 画布按 `projectId` 键控重挂：切换项目即全新实例，旧项目的读在途标记/草稿/就绪态不继承；旧读回包经卸载清理整体丢弃，不再发布图/修订/就绪/错误，也不再触碰共享 autosave 状态。删去因此冗余的项目切换重置 effect，项目内刷新行为不变。
- 证据：新增生命周期回归（A 三次真实读取=工作台主体/任务页刷新/模型读取全部到达挂起门禁→同树切 B→B 真实读出唯一节点→三个 A 旧响应事件均到达且均为 200→B 内容/就绪/共享状态不变、无报错）；旧代码下该用例红（B 读被共享在途标记压住，唯一节点 60s 未出现），新代码下 `model-load-state.spec.ts` 5 通过；`tsc+vite` 构建通过；开发构建 StrictMode 重放下模型页一次真实冒烟到达就绪（临时用例，验后删除）。工作台内无跨项目切换 UI，用例以路由自身支持的同树 `:id` 切换驱动真实挂载生命周期，未新增产品特性。electric 口改名 400 与 UI 建项目起始年既有用例失败仍是主线既有问题，本片未动。本条不表示 0.14 完成，切片待 Codex 复审。

### 2026-10-16 — `0.14.0` 模型页读取/刷新顺序收口（待复审）

- 在上一笔就绪门禁上补齐读写顺序：刷新在途或读取失败未恢复时画布只读（面板条目不可拖拽、节点不可拖/连/选、侧栏隐藏、校验禁用），陈旧提示不可关闭、持续到成功恢复；保存进行中刷新按钮禁用，读回旧修订不再覆盖本次保存。重试进入真实加载态（未就绪清旧错、按钮在途卸载/禁用），读回调单飞互锁，无重叠请求与乱序覆盖。
- 证据：`model-load-state.spec.ts` 4 通过（定向延迟重试：加载态可见、重试按钮在途消失、只派发一次模型读；已加载图定向延迟刷新：在途不可写→失败保留 6 节点旧图与持久提示、零草稿写→显式恢复后侧栏改名 PUT 200；描述符 500→图不就绪→重试重取注册表恢复；注入噪声精确计数）；`tsc+vite` 构建通过。electric 口改名 400 与 UI 建项目起始年既有用例失败仍是主线既有问题，本片未动。本条不表示 0.14 完成，切片待 Codex 复审。

### 2026-10-16 — `0.14.0` 模型页读取状态收口（待复审）

- 模型页必需读取改为就绪门禁：加载中只显示加载态、不渲染可写画布/面板；读取失败显示可见本地化错误与明确重试，不再清空为可编辑空图，不再误标“已保存”；只有一次真实成功读取（含可解释的注册表描述符）后才开放编辑并采用服务端修订。成功空模型仍是合法可编辑空态。刷新失败保留旧图并横幅提示，不静默转空图、不重置保存/冲突态；项目切换重置就绪态。
- 证据：新增 `model-load-state.spec.ts` 2 通过（定向 500→无可写空图/无伪已保存/零草稿写→重试恢复真实 6 设备图→侧栏改名 PUT 200 回到已保存；定向延迟→加载态无写→释放后成功空模型可编辑；注入噪声精确计数）；`tsc+vite` 构建通过；`model-new`/`auth-navigation-model` 场景 2/3 在 UI 建项目对话框必填起始年处失败，系 `ProjectsPage.tsx`（本片未动、与主线同字节）与旧用例的前置不一致，属主线既有问题未动。另发现既有缺陷：画布 `ENERGY_CARRIERS` 未跟注册表 `electricity` 更名，electric 口设备改名重建连接 400，本片未碰（改名验证改用 heat 口设备）。本条不表示 0.14 完成，切片待 Codex 复审。

### 2026-10-15 — `0.14.0` 数据集读取契约与纯映射收口（已复审）

- 新增 `features/datasets` 唯一归属：`contracts.ts` 声明后端实际信封（列表 `{datasets: [{dataset, latest_version}]}`、详情 `{dataset, versions}`、上传 `{dataset_version, diagnostics}`）与版本/质量 DTO，`mappers.ts` 为纯映射（不导入 HTTP 层）；`api/client.ts` 只保留传输层与 `api.datasets` 调用面，直接消费具名键。畸形体自然抛错可见，不再以 `asList` 空列表伪装成功；空 `{datasets: []}`、空 `versions` 与 `latest_version=null` 仍为合法并原样保留。
- 去猜测值（沿用上一笔）：非空列不再补 0/`hourly`/480，字段说明只取已发布的 `description_zh`；`resolution` 空字符串与 quality/provenance/license/事由 null 等合法缺席语义保留。上传与读取共用同一映射。
- 字段类型与后端权威发布值对齐：`DatasetFieldType = 'datetime' | 'float' | 'integer' | 'decimal'`（通用时间戳/float 数值/step 序号/价格序列四处构造）；从未发布的 `int`/`text` 不再列入，`integer`/`decimal` 直接透传不归一化。v2 质量报告展示语义未动。
- 证据：`dataset-version-mapping.test.mjs` 18 项通过（含真空列表、畸形信封可见抛错、integer/decimal 保留）；Docker 前端构建（tsc＋vite）通过；D2/D3/D5 读路径浏览器通过；`device-data-upload` 在主线基线同样失败，属既有问题未动。Codex 复审 `df58cda` → `03871ff` 后合入主线，复用本轮定向证据，未重复运行大测试。本条不表示 0.14 完成。

### 2026-10-15 — `0.14.0` 路由分块加载失败可见（已复审）

- 顶层与工作台嵌套路由共用同一 `PageLoadError` 失败组件：已发版页面模块缺失或分块加载失败均显示可见本地化错误与重载重试，不再回退永久“加载中”占位；正常 Suspense 加载指示保留。证据：Docker 前端构建（tsc＋vite）通过；新增 `page-loading.spec.ts` 4 通过（数据页正常导航、分块中止后可见错误、解除后显式重试到达目标页、顶层分块失败可见；旧占位语义下失败用例复现为红）。本条不表示 0.14 完成。
- Codex 收口：错误页不显示源码文件名；故障注入只中止目标 DataPage/HelpPage 分块且核对一次中止，所有场景保留错误监控，顶层/嵌套均实测显式重试恢复。空白项目配置读取先等待真实响应，消除导航时序对 404 次数的影响，不放宽错误白名单。Docker 前端构建及四个 Chromium 场景通过，用户故障指南同步。

### 2026-10-15 — `0.14.0` 错误信封与文案收口（已复审）

- 删除 `toApiError` 中无生产者的裸顶层 `{diagnostics}` 兜底及其伪造的 `VALIDATION-FAILED` 码；标准 `{error}` 信封解析与 `params.diagnostics` 透传不变，无信封错误体仍走可见通用文案。
- 模型页复用共享 `errorMessage`，不再把普通异常消息伪装成翻译键，409 写冲突处理保留；非 404 HTTP 异常采用已登记的 `API-REQ-003`，保留实际状态、详情与 HTTP 头，并修正中英文状态码插值。
- Docker 定向验证：应用入口与协议套件 30 项通过，前端错误信封与共享文案断言 16 项通过，tsc＋vite 构建通过；独立临时环境的 Chromium 验收从模型页点击校验，经真实后端 405 确认错误信封与状态码文案；静态检查仅入口文件原有两条导入告警。本条不表示 0.14 完成。

### 2026-10-15 — `0.14.0` 失败/超时/已取消任务手动重试 PG 收口（已复审）

- 手动重试仅允许失败/超时/已取消任务回到排队（复用同一快照与幂等键，新尝试在领取时创建）；已完成任务永不重开，非终态不可重试，均 409 无变更。终态触发器、领域迁移表与重试用例三处同时承认该唯一授权迁出，其余终态迁出仍阻断。重试清残留取消信号，新尝试不被旧信号立即取消。
- 证据：随仓 opt-in PG 回归 `test_task_retry_pg.py`（`IESPLAN_TEST_PG_URL` 指向隔离 disposable PG，缺省跳过；每测建唯一专属 schema 并只删该 schema）：失败/超时/已取消三态经公开重试接口 200 回到排队、同任务 id/同快照值/同幂等键、领取为新尝试、历史保留；已完成重试 409 无变更；completed 直接改 running 被触发器拒绝（无异常即红）。SQLite 任务状态面 57 项通过（含失败重试同快照、已完成 409、残留信号清除）。本条不表示 0.14 完成。

### 2026-10-15 — 任务输入载入项目草稿/结果绑定所选任务（已复审）

- 每项目可编辑工作区即其草稿：切换计算任务将其整套冻结输入（模型/装配内容、数据集版本绑定、规划与财务输入、计算配置、评价确认、任务参数）载入草稿，后续编辑只改草稿；只有确认提交、实际发起计算时才固化为新任务。结果、评估和报告导出跟随同一所选任务，默认最新完成的计算任务，未完成或无结果不回退；导出前须完成该任务结果的评估。Docker 定向验证：任务切换/编辑/提交浏览器全链路、并发选择串行、最终编辑落定、直达失败单次可见及显式重试，以及 tsc/vite 构建门禁。本条不表示 0.14 完成。

### 2026-10-14 — 项目草稿与任务输入/结果关系文档澄清

- 删除项目成员残留措辞，明确每项目工作区即草稿、任务切换载入冻结输入、发起计算才创建新任务，以及结果/评估/报告绑定同一任务。使用者指南补充导出前评估要求，并如实标明整套输入联动尚在完善；本条仅记录文档修订，不表示该功能已验收完成。

### 2026-10-14 — `0.14.0` 数据页项目主体三态与项目无时区收口 D3（复审通过）

- `WorkbenchProvider` 新增 `projectLoading`/`projectError` 三态：`DataPage` 加载中只转圈（无可写表单、无项目名、无伪默认），主体失败只显错＋`refreshDetailed` 重试（重试回到加载分支，结构上不可重复点击），成功才显示数据页与可写控件；D2 的列表/版本独立错误路径不动。
- 项目不设置时区：删 `Project.fixed_utc_offset_minutes` 类型字段（后端 `GET /projects/{id}` 本就没有该字段）、工作台头部与数据页头部的项目时区展示；上传/样例对话框保留既有 `480` 表单初值（注释明确非项目时区）；数据集版本行/详情与上传表单的版本偏移展示不变。
- 删无消费者的 `data_utc_mismatch`/`data_fix_offset` 中英键（rg 确认后端无此诊断码、前端除定义外无消费者）及仅剩定义的 `ies.workbench.utc` 键；格式化偏移的注释也改为由数据集版本提供。
- 指南同步：`getting-started` 删除新建项目选偏移步骤（创建表单本就没有该输入）、`concepts-and-limits`、`data-preparation`（偏移在数据集版本中声明，step 文件连续 step 无时区）、`system-modeling` 去掉“项目时区”。
- 复审补清：移除无消费者的旧项目 UTC 偏移中英界面文案；live 用户指南与前端界面均只将固定 UTC 偏移归属到数据集版本。
- 证据：前端构建（tsc＋vite，随 web 镜像构建）通过；新建浏览器用例 `data-project-d3.spec.ts` 1 通过（真实进入页面、API 正文不 mock，仅对目标 `GET /projects/{id}` 做延迟/500；延迟期无下载模板按钮、无项目名、无写 POST，恢复后项目名与项目响应一致、版本行偏移与版本响应一致；500 后只显错＋重试，重试恢复且不补第二次列表读取；预期噪声仅主体 500×1 与既有计算配置 404×1）。首次失败系用例把 `count()` Promise 直接断言（缺内层 `await`），改正后通过；D1/D2 未重跑。此项不代表 `0.14.0` 整体完成。

### 2026-10-13 — `0.14.0` 导出返回本地下载会话 R9（待复审）

- `api.exports.excel/package` 不再构造含 `report_type/object_id/generated_by/generated_at/status` 的伪持久化 `Report`（其中项目包还曾伪造 `report_type: 'pdf'`）；两者直接返回本地下载会话 id（number，一次下载引用），`download()` 仍按此 id 取短期 token 下载；删除 `Report/ReportType/ReportStatus` 死类型（已确认无其他真实消费者）并同步四处页面调用点。
- Excel 是结果报告、项目包是完整项目现场导出（不是报告），职责不变；不改后端导出行为、评估要求与包内容，不改页面文案。`ExcelExportInput.report_type?` 输入字段保留（输出形态之外，未动）。
- 证据：前端构建（tsc＋vite）通过；既有 Excel 导出浏览器验收（`financial-evaluation` 封存下载、`excel-export-lang` 中英）与 R7 用例复跑通过；R7 node 断言同步为会话 id。未跑全量。此项不代表 `0.14.0` 整体完成。

### 2026-10-13 — `0.14.0` 接管确认去请求体 A2（待复审）

- `POST /api/auth/confirm-takeover` 端点签名无 body 参数，身份全走 Cookie/Bearer（`AuthCtx`）；前端删除被忽略的 `{token}` payload 与 `confirmTakeover(input)` 签名，两调用点改为无 body 确认；删除随之失效的 `loginResult` 状态；仅纠正该路径上“轮换凭证/全新 token”过期注释（后端明确不轮换，当前窗口凭证即最终凭证）。
- 保留响应 token 用途、Cookie/Bearer 认证与接管业务逻辑，不动 A1 已删字段之外的认证行为。证据：前端构建（tsc＋vite）通过；新增 `takeover-no-body.spec.ts` 1 通过（第二窗口接管 POST 无 body、接管后会话继续有效）；既有场景 1 通过。同文件场景 2/3 既有失败不变（A1 已在干净基线确认，与认证改动无关）。此项不代表 `0.14.0` 整体完成。

### 2026-10-13 — `0.14.0` 登录“记住我”无语义清理 A1（待复审）

- 登录页“记住我”勾选从未进入后端语义（后端 `LoginRequest` 仅用户名/密码/设备，`remember` 键全仓无消费、被 pydantic 默认忽略）：删除该 Checkbox、组件状态、`LoginRequest.remember` 字段及中英文文案键；不新增持久登录、TTL、会话期限或其他认证行为，不动 A2 接管 payload。
- 用户指南无该选项文案，无需同步。证据：前端构建（tsc＋vite）通过；既有登录链 `auth-navigation-model.spec.ts` 场景 1（登录/改密/退出/接管）通过且未引用该控件。同文件场景 2/3（项目创建/画布）在本片改动外失败，已在干净基线（stash 后重建）复跑同败，为既有问题（创建表单起始年校验与用例不同步），与本片无关，未动。此项不代表 `0.14.0` 整体完成。

### 2026-10-13 — `0.14.0` 导出先评估再导出 R7（待复审）

- 删除 Excel 导出链隐式创建评估：`resolveAssessmentId` 无既有评估即抛缺评估业务错，不再 `POST …/result/assess`，删除 `catch` 后虚假 fallback 注释；真实接口/网络错误直接透传，不伪装成无评估。
- 两导出入口均给出明确引导：结果页提示并复用现有“重新评估”入口；独立导出页提示并提供到结果分析的导航（携带当前证据包 `?package=`，落地即选中待导出结果）。已有评估时继续引用最新一条并正常导出。
- 收口：删除无性能依据的 `pkgAssessmentCache`（显式重评估后导出曾引用旧评估）；导出每次真实读取评估历史最新一条。空历史引导分支在真实链不可达的事实保留（Worker 证据提交同事务必写系统评估），链接包参数为单表达式直写、仅代码复核，未用假业务状态冒充端到端。
- 用户指南明确先评估再导出及导出不创建评估；新增 node 适配层用例 `export_no_implicit_assessment.test.mjs` 14 项通过（空历史/未映射即缺评估错且零写请求、有评估引用最新 id、列表 500 原错透传）。浏览器用例 `export-assessment-r7.spec.ts` 2 通过（真实链路：显式重评估是唯一 assessment POST，导出零新增创建且 Excel 引用列表第一项；评估列表定向 500 时显真实错误、不吞成缺评估引导）。空历史引导分支在真实链不可达（Worker 证据提交同事务必写系统评估），仅由适配层用例覆盖。未跑全量/其他已审切片。此项不代表 `0.14.0` 整体完成。

### 2026-10-13 — `0.14.0` 数据集预览无行级能力明示 D5（待复审）

- 后端详情只返版本元数据、无行级预览端点；`api.datasets.sample` 收敛为 `versionFields`，只返回最新版本真实字段名，不再携带 `rows`/`total_rows`/`rows_available` 空载体；`DatasetSample` 类型一并删除。
- 预览对话框只显示“数据预览暂不可用”说明＋版本字段信息，不再显示空表/行数；不可达的有行渲染分支已删除，不保留。
- 数据准备指南同步为准确可操作的当前行为；新增浏览器用例 `data-preview-d5.spec.ts` 1 通过（真实页面打开预览入口：暂不可用说明可见、对话框内无表格/无行数、字段信息与公开版本响应一致）。D1/D2/D3/R1/R2/全量未重跑。此项不代表 `0.14.0` 整体完成。

### 2026-10-13 — `0.14.0` 结果页 IRR 状态走封存字段 R1/R2（待复审）

- 结果视图适配层删除伪造的 `diagnostics: []` 及其 `ResultsApi` 契约字段（后端 `result_view` 本就没有该字段）；`ResultsPage` 删除 `inferIrrStatusKey` 诊断猜测、`resultDiag` 状态与已恒空的诊断折叠区、`DiagnosticLine`（仅服务于该假链）及相关导入。
- 旧财务摘要徽章改走封存事实：新增 `irrStatusToKey` 唯一映射（即封存卡既有语义：`normal`→唯一解、五枚举直通、未知回 null），摘要与封存卡共用；无财务评价块或状态不可显示时摘要侧整行不展示，不补默认值。
- 未动：`TaskDetail` 真实 diagnostics、任务/导出诊断链、后端结果契约与财务求值；封存卡未知状态仍显 `—`（既有语义保留）。`ies.result.assessment` 中英键已随假链删除（rg 确认除定义外无前端引用；`assessment_history` 等仍被使用，未碰）。
- 证据：前端构建（tsc＋vite，随 web 镜像构建）通过；新增 node 适配层用例 `result_view_no_synthetic_diagnostics.test.mjs` 6 项通过（返回对象无 `diagnostics` 键、有块/无块透传）；新增浏览器用例 `result-irr-status-r1r2.spec.ts` 2 通过（真实求解：封存任务摘要与封存卡同显 HTTP 封存 `irr_status` 对应标签且全页仅 2 处；metrics-only 任务全页无 IRR 状态行，HTTP 与缺席原因一致）。D1/D2/全量未重跑。此项不代表 `0.14.0` 整体完成。

### 2026-10-13 — `0.14.0` 数据页可信项目上下文收口 D3/D4（1/2 死路径清理，复审通过）

- `DataPage` 项目 ID 唯一取自 `useWorkbench().projectId`：删可选 prop、路由解析、独立挂载兜底与无项目版本 `[]` 路径（唯一生产挂载即工作台嵌套路由，无真实使用方）；`datasets.list` 的 `project_id` 改为必填类型，删无项目空页伪成功分支，两处生产消费者接线不变。D2 整组发布、错误/重试与合法空态保留。
- 未闭环：`useWorkbench().project=null` 仍混淆加载中与加载失败，数据页空项目信息时仍显示 `±14h`/`480` 猜测；共享上下文补充加载/错误状态的最小方案已批准，另片实施，本片未动。
- 证据：前端构建（tsc＋vite）通过；复用 D2 浏览器用例与 D1 模板用例各 1 通过。此项不代表 `0.14.0` 整体完成。

### 2026-10-13 — `0.14.0` 数据集版本加载失败可见 D2（复审通过）

- 数据页加载改为列表与全部版本同批发布：删逐数据集 `catch→[]`，任一版本读取失败即整组失败并用已有加载失败＋重试呈现；新上下文/刷新即清旧表格与版本弹框目标，旧版本不可再交互绑定。合法空版本仍正常显示“无版本”。版本成功 DTO 直接类型化消费，未新增复验。
- 证据：前端构建（tsc＋vite）通过；新建浏览器用例 1 通过（无求解：公开建两数据集其一真实采样出版本，版本弹框编号/分辨率与同一版本响应同源；同一项目有版本条目失败时整组错误、成功条目亦不发布、无伪“无版本”/可绑定，重试后真实行与合法空恢复；导航后新挂载失败只剩错误重试，重试后为合法空而非恢复出版本；零上传/绑定 POST）。开读清旧 state 见源码，浏览器不声称 state 沿用覆盖。此项不代表 `0.14.0` 整体完成。

### 2026-10-13 — `0.14.0` 数据模板下载失败可见 D1（复审通过）

- 数据页 `downloadTemplate` 删失败时本地 `csvTemplate` 回退：失败只用已有 notice 显错，不触发下载、不报成功，按钮恢复可再点重试；成功通知只在真实模板请求成功且实际下载后出现。移除该回退专用的 `csvTemplate` 导入，`lib/datasetCsv` 其他生成与调用不动。模板形状/字节/文件名现行语义不变。
- 证据：前端构建（tsc＋vite）通过；新建浏览器用例 1 通过（无求解：数据页定向模板 500 时明确报错、无“模板已下载”、零下载事件、按钮可再操作且零上传/版本写入 POST；解除后重试真实下载，文件内容与端点实际响应全文一致）。此项不代表 `0.14.0` 整体完成。

### 2026-10-13 — `0.14.0` 任务详情与证据收集失败可见 R4（复审通过）

- `api.tasks.get` 删 `/result` 补充读取的 `catch` 置空：`result_available=false` 仍合法不读直接返回；明确可用时补充读取失败直接 reject。结果页证据收集删 `get.catch→null` 跳过，任一详情失败即整组失败，用已有全局错误＋新增收集重试（仅重读列表与详情）；空收集早返不再吞掉全局错误，失败期不显示“暂无结果”空态。导出页 `allSettled` 跳过改为 `Promise.all` 整组失败，任一必需详情失败即明确加载失败＋重试，不降到其他包；失败期不显示“暂无可用结果”、导出按钮保持禁用。任务详情页已有错误处理可直接消费 reject，未动。
- 证据：Docker 适配层收集定向 6 项通过（详情失败/`result` 补充失败均 reject、不可用成功且零 `/result` 请求、成功证据包身份精确）；前端构建（tsc＋vite）通过；新建浏览器用例 2 通过（同一真实 HiGHS 求解：结果页详情 500 与 `/result` 500 均全局失败可见、可重试，不伪装空条目，恢复后同一任务/证据包 ID，零任务/评估 POST；独立导出页 `/result` 500 明确加载失败、无“暂无可用结果”、按钮禁用，重试后恢复可导出且仍零 POST，真实下载的 excel POST 体 `evidence_package_id` 与本次包 ID 一致且文件非空；客户端路由切空项目时旧条目不清留、失败只剩错误重试，恢复后真实空态）。收口修正：收集 effect 启动即清旧条目与旧选择；补充元数据必需字段直接消费（去 `??0`/默认 complete/`pkgId>0` 过滤）；空收集早返不再吞全局错误（trace 证实为第四处吞错）。此项不代表 `0.14.0` 整体完成。

- Codex 复审至 `d8a484d` 后合入主线，复用上述 Docker 定向证据，未重复运行测试。项目间导航用例经项目列表会卸载原结果页，不作为同组件状态复用的浏览器证明；收集启动清旧状态经源码核对，测试注释已纠正。`0.14.0` 尚未整体完成。

### 2026-10-13 — `0.14.0` 计算步曲线读取失败可见 R3（复审通过）

- `api.results.hourly` 删单序列 `catch→null` 缩水与 `series.filter`：引用存在后任何分页失败整组抛错；合法缺席只认后端显式 `hourly_refs=null`/空数组/空序列集合，返回明确 `{absent:true}` 类型（metrics-only 真实无引用即缺席），真实 404 对象缺失仍是失败。结果页去掉 `.catch(()=>null)`，主结果与曲线读取分离：曲线失败不清财务/指标/摘要，曲线区独立呈现加载/合法缺席/读取失败＋重试；重试仅重读所选任务曲线（序号 guard 防旧读覆盖新选择），不重求解不重评估。
- 证据：Docker 适配层缺席/失败定向 11 项通过（null/空数组/空序列判缺席且零分页请求、单序列失败与后续页失败整组抛错、对象缺失 404 判失败非缺席、成功值身份完整；缺席仅三形态直接类型化，无形状验证器）、17 序列消费回归 5 项通过、分页 12 项保留；前端构建（tsc＋vite）通过；新建浏览器用例 3 通过（同一真实 HiGHS 求解：全部分页定向 500 时曲线错误可见、无图表，已封存建设总额/付款行原样保留，解除拦截后重试恢复图例与点数一致且无任务/评估 POST；曲线响应被 Promise 闸门挂起期间（至少一个真实请求已进入闸门、响应未释放）封存财务与规划解变量已显示、无图表，释放后恢复为真实值；该闸门测试另在 3601622 前序代码的隔离临时环境做阴性对照——挂起期间规划解未显示而失败，现代码通过；公开 metrics-only 任务结果页显示缺席说明、无错误无图表，HTTP `hourly_refs` 为 null 一致）；主结果状态先于曲线发布，卸载/切换作废在途曲线与重试读；相邻 `hourly-steps` 成功路径回归沿用前片 1 通过证据（本轮未改成功路径消费语义）。此项不代表 `0.14.0` 整体完成。

- Codex 复审 `3601622` → `3e7e98c` → `b262b74` 后合入主线；核对闸门未释放时的真实财务/规划解断言及旧代码阴性对照证据，未重复运行测试。后续任务详情与证据收集失败可见另片处理，`0.14.0` 尚未整体完成。

### 2026-10-13 — `0.14.0` 求解步序列发布与封存闭环 R5/R6（复审通过）

- Generator 在建变量同一路径形成 `step_series` 声明（序列身份＋按 step 顺序的显式求解列＋步数＋业务单位，无步变量为空数组）并写入 Bundle `parameters.json`；ResultAdapter 按声明用同次主解恢复业务单位序列到 `ComputeResult.outputs.series`（随 solution 发布，metrics-only 缺席；无声明旧 Bundle 直接协议失败）；application 将统一序列序列化为 hourly 对象并在提交同一事务内封存引用（含身份/单位元数据），`read_hourly` 公开实例与变量身份；前端删旧字段名猜测链，按公开身份/单位通用选取分组展示，计数与入图序列同源。内置 generator/adapter 升主版本到 2.0.0（组合根/精确引用/默认示例/相关规范与定向测试同步，无旧别名与回退）；ComputeResult 保持 2.0.0，CalculationConfig 未动。
- 证据：Docker 后端定向——生成器声明测试（列真实存在于同次模型变量且单位同源）通过；adapter 4 项（逆序声明恢复、metrics-only 缺席、旧 Bundle 拒绝、未知列拒绝）通过；Worker 封存 3 项（声明→求解→对象→引用闭环一致且有非常恒序列、metrics-only 缺席、评估失败整笔回滚）通过；邻接 `TestSingleUnitSeal`＋逐时 API 回归 9 通过；适配层分页原 12 项保留。Docker 前端构建（tsc＋vite）通过；重建的浏览器用例 1 通过（同一真实 HiGHS 求解：引用身份/单位/行数、分段分页一致、图例与 API 身份一一对应、y 轴标题与 API 单位集合一致、步序号轴、无 168/小时旧文案）。此前 `hourly_refs` 为空的失败证据保留在 `docs/reviews/2026-10-13-0.14-hourly-gui-block.md`，不倒改当时事实。此项不代表 `0.14.0` 整体完成。
- 2026-10-13 定向修正（待复审）：删前端旧协议并集/16 条静默截断（声明列表全量消费）与 `series_id`/未知单位组掩盖；删 adapter 逐项结构校验（缺键自然失败）并一次构造列下标共享两条取值路径；封存侧只分支“未请求/合法空”后直接消费，空窗口返回同一身份单位；API 夹具迁现行带元数据对象。证据：adapter＋provider 25 通过、封存类＋逐时 API 23 通过、17 序列消费回归 4 项通过、分页 12 项保留、前端构建通过、浏览器用例重跑 1 通过（含空窗口身份单位断言）。

- Codex 复审至 `d1cdac4` 后合入主线：前置 R5/R6 的 GUI 阻断已由真实求解闭环消除；复用上述 Docker 定向证据，未重复运行大测试。曲线读取失败的可见状态留下一独立切片，不代表 `0.14.0` 整体完成。以下前置条目保留当时阻断事实。

### 2026-10-12 — `0.14.0` 计算步序列展示与分页消费收口 R5/R6（前置记录）

- 删除无权威的 `resolution: ''` 伪造值及前端相应类型声明（`api.results.hourly` 现只返回 `{ flows }`）；文案与横轴改按计算步序号展示（标题“计算步曲线”、轴标题“计算步/step”、刻度去掉 `H` 前缀）；展示计数取自实际取得的数据点数，不再硬编码 168；单字段超后端 `MAX_HOURLY_LIMIT=50000` 时按公开 `next_start` 分页读到 null 为止并拼接。抽稀策略与求解序列未动；单字段吞错与页面空态留 R3 后续片。
- 用户指南同步真实行为：曲线展示已读取的全部数据点（抽稀只影响渲染）；Excel 报告含版本/快照/指标表/设备配置/财务/环境/工程摘要表、不含逐步数组，不再把“完整数据请导 Excel”当权威。
- 证据：Docker 前端构建（tsc＋vite）通过；新增适配层分页定向测试 4 组 12 项全过（单页/两页/超 50000 三页/空序列，断言请求参数与拼接真实值）。浏览器验证被阻：同一真实求解（优化任务，证据包 complete）的结果视图 `hourly_refs` 为 null，曲线卡无数据不渲染——生产代码只有 hourly 的读取/校验而无任何封存写入点（Worker 载荷键固定为 outcome/compute_result/receipt/bundle_manifest/prediction/rounds/financial_evaluation），任何真实求解均到不了新文案/步序号轴的 GUI 断言；未伪造数据、未新建 Worker 封存（超出本片范围）。待 Codex 裁决补齐逐步封存或调整验收口径。此项不代表 `0.14.0` 整体完成。

### 2026-10-12 — `0.14.0` Excel 导出语言契约 R8（复审通过）

- `ExcelExportInput` 增 `lang?: 'zh' | 'en'`（与后端 `ExcelExportRequest` 允许值一致）；结果页与导出页改为真实类型赋值，删两处 `as`；适配层直读 `input.lang`，保留后端已定义的缺省 `zh`（`input.lang ?? 'zh'`）。共类型、两页面、请求适配三个消费点；评估创建/缓存/证据/财务链未动。
- 证据：Docker 前端构建（tsc＋vite）通过；新浏览器用例 1 通过——结果页中文默认/英文导出、独立导出页中文默认/英文导出，POST 语言值与选择一致且同一证据包，下载内容生成语言行全文对应且互斥（中文“生成语言: 简体中文 / Language: zh”、英文“生成语言: English / Language: en”；报告其余标题/列名固定中英双语，本片未改单语、不断言整份报告已本地化），原始 API 无 lang 调用下载为中文。用户行为未变，无新增使用者规则。

### 2026-10-12 — `0.14.0` 帮助中心场景 8 对齐（复审通过）

- 场景 8 三处断言按 manual 权威与现行控件修正（仅测试，无生产改动）：代码块/表格改到确有该元素的系统架构蓝图章节并核对真实内容（`GeneratorProvider`/`DeviceDescriptor`），快速开始无代码块、宪法无表格不作渲染断言；返回应用改走顶部统一导航。旧失败是测试假设与现行内容不符，非渲染缺陷。
- 证据：Muse 的 Docker 浏览器场景 8＋深链接＋语言跟随 3 通过；web 构建（帮助生成＋tsc＋vite）通过。Codex 复审 `758b8eb` 的修改及关键断言后合入，未重复运行测试；用户行为未变，无新增使用者规则。此项不代表 `0.14.0` 整体完成，也不代表全部帮助中心场景已验收。

### 2026-10-12 — 取消画布人工验收例外

- 按用户裁决取消画布拖放与接口连接必须人工核查、不得使用 Playwright 的规定；宪法升至 `1.12.3`，GUI 统一使用 Docker 中的 Playwright 完成真实交互验收。
- 同步 AGENTS、CLAUDE、前端与发布指导、Roadmap 和使用者指南；不改变业务代码，不将本次规则修订视为已完成画布验收，历史证据保持原义。

### 2026-10-12 — `0.13.0` 文档收口（复审通过）

- 根 README 与版本状态统一为最新完成开发里程碑 `0.13.0`、下一开发目标 `0.14.0`；正式产品元数据仍 `0.1.0`、未正式发布（未改 `pyproject`/`package` 版本、镜像标签或 Git 标签）；根入口“完整版本与恢复体验”按已验收事实调整。
- Roadmap 按维护规则删除整个已完成 `0.13.0` 段落，保留 `0.14.0` 及后续内容；退出审计追加最终快照。旧条目保留当时事实，未倒改历史“未完成”。
- Codex 复审 `fc20abf` 并合入主线，确认 `0.13.0` 完成。复用本轮 Docker 帮助内容生成及前端构建通过证据；帮助中心场景 8 仍失败，其快速开始代码块断言与现行正文不符，按 `0.14.0` 范围继续核查，未宣称帮助中心浏览器验收全绿。
- 前端指南澄清响应按唯一公开 DTO 直接消费；“严格契约”不要求对可信内部交接新增逐字段重复验证、摘要比对或默认值回填。

### 2026-10-12 — `0.13.0` 审计查看复审通过并合入

- Codex 复审 `9506cbb` → `cc5e386` → `cdbea5e` 后合入 `master`：管理员只读入口、分页不重不漏、读取失败可见及既有权限边界通过；未增加内部重复校验。
- 浏览器测试按精确审计记录 ID 核对本轮五类事件的操作、操作者、对象和原始发生时间，取消全站记录必须发生在当天的假设。复用 Muse 的 Docker 定向证据：后端分页 3 项、审计浏览器 4 项通过；本次复审检查代码与断言，未重复运行测试。
- 原退出审计的审计 GUI 缺口及两处过时文字已关闭；`0.13.0` 功能退出标准已满足，剩余 README、Roadmap 与版本状态文档收口，暂不启动 `0.14.0`，未执行正式发布或推送。

### 2026-10-12 — `0.13.0` 审计查看收口 R1/R2/R3（待复审）

- R1 分页漏行修正：`query_audit` 的 `next_cursor` 改为最后一条实际展示行 ID（旧实现用未展示探测行，下一页 `id < cursor` 永久跳过该行；如 ID12..1 首页丢 ID2）。旧行为由新回归测试在旧代码上复现红、新代码绿。
- R2 删除审计查询链的内部逐字段重复验证：`auditEntryFromServer` 改为可信字段一次直接映射，无回填、无类型猜测；请求失败仍走既有错误链展示。仅此链，未动其他客户端函数。
- R3：操作者类型恒保留（`system` 等无 ID 事件不再显示为“—”）、删除未消费 `AuditFilterInput`、指南“时间倒序”改为准确的“记录 ID 倒序”（未改后端排序/游标协议）。
- 证据：Docker 后端 `test_refactor_slice08` 3 通过（含 12 条 limit=5 逐页精确 ID/顺序/末页无游标）；浏览器审计 4 通过——action 筛选仍是全站结果，在其中按精确 entry ID 定位本轮已知事件（11 版本＋v1/应用/恢复＋导入两类，版本创建/恢复/应用/导入提案/导入完成五类），核对各列等于管理员公开查询的真实记录（含实际 occurred_at，不对他人历史行做日期假设），全站行 entry id 唯一；相邻回归按需执行。`0.13.0` 未完成。

### 2026-10-12 — `0.13.0` 管理员只读审计 GUI（待复审）

- 管理员顶部导航新增“审计日志”(`/admin/audit`，`RequireAdmin` 守卫)：只读展示已记录事件的时间/操作/操作者 ID 与类型/对象类型与 ID/`request_id`/`trace_id`；名称不可得只显示真实 ID，不补历史名。操作、对象类型/标识精确筛选（标识无类型不发送并提示）；游标翻页；加载/空集合/失败分别展示，失败保留筛选可重试，迟到响应丢弃。
- 审计查询链收敛到真实契约：`AuditEntry`/`AuditListParams` 与 `entry_to_dict`/`GET /admin/audit` 一一对应，去掉 `object_type` 改名、`project_id: null` 虚构、`after` 冒充明细、`from/to` 改名与未消费 `project_id`；无项目过滤语义，不新增端点、不放宽权限、不建管理平台。
- 顺手收口审计报告指出的两处过时文字：版本页头注释、结果“选择”确认中“应用方案尚未交付”（选择仍仅标记采用，应用派生版本的区别保留）。
- 证据：Docker Playwright 4 通过——真实求解/应用/恢复/导出/导入后按动作/操作者/对象三元核对版本/恢复/应用/导入审计行、翻页 entry id 唯一、筛选定位、无类型标识不发送、读取失败重试保留筛选、工程师无入口/直访回列表/直接 API 403（模拟故障为路由 abort，已标注；API 脚手架准备事件，被测查看/筛选/翻页走 GUI）。邻接版本/恢复/导入 14 通过、结果方案 4 通过。`0.13.0` 未完成。

### 2026-10-12 — `0.13.0` 退出审计与剩余范围

- 只读退出审计报告 `7dac83a` 已复审合入：版本创建、方案应用、历史来源、恢复与导入 GUI 已交付；审计记录虽已写入，尚无 GUI 查看入口，`0.13.0` 未完成。
- 剩余切片限定为管理员只读审计查看，沿用管理端查询权限与已有记录；Roadmap 删除已交付的导入 GUI 事项，不启动 `0.14.0`。

### 2026-10-12 — `0.13.0` S4-C 导入 GUI 状态收口 C1/C2（复审通过）

- “打开新项目”与普通关闭统一重置对话框本地流程状态，重开导入即选择文件入口，不残留旧成功文案/旧项目打开按钮（C1）。
- 区分导入成功与列表刷新：刷新失败单独可见、可只重试列表读取（不重发确认、不重传文件）；正常路径等待刷新成功后才展示“已刷新”（C2）。
- 删除 `ProposalSnapshotDto`/`toProposalView` 冗余别名转发，展示快照直接用 `ProposalView`；集中 `client/types` 未动（`0.14` 范围）。
- 证据：Docker Playwright 新增 C1（打开→返回→重开即全新）与 C2（列表 GET 定向失败后导入仍成功、重试只 GET、确认/上传 POST 各 1 次）通过；原 4 项导入回归与版本邻接同步执行。`0.13.0` 未完成。
- 复审：`7b59703` → `3ad55da` 已快进合入主线。C1 用例通过整页导航返回列表，只证明重载后的用户流程；当前路由离开列表会卸载页面，不能据此声称旧实现存在可复现的返回残留故障。导入 6 项与版本邻接 3 项 Docker 浏览器验收通过，下一步为 `0.13.0` 退出审计。

### 2026-10-12 — `0.13.0` S4-C 项目包导入 GUI（复审通过）

- 项目列表新增“导入项目包”入口：上传包文件后展示服务端提案（包内项目名/币种/暂存对象数），用户明确“确认导入”后才创建独立新项目并刷新列表、提供打开入口；确认前 `project_id=null`，不导航、不预建、不覆盖源项目。
- 上传失败逐项展示服务端 `params.reasons`；确认失败保留同一提案供重试（按钮级重试，不重传文件）；取消确认仅关闭界面，不删除后端提案（尚无取消/提案列表 API，未新增机制）；写请求飞行中禁用文件更换与对话框关闭，迟到响应按序号丢弃。
- 证据：Docker Playwright 4 通过——公开导出下载→GUI 上传→确认前列表无新增→确认→新项目可打开（草稿详情可用，当前电价 0.95，两版本共存，恢复 hist-a 得 0.75，源项目仍 0.95）；取消不建项目；非法包原因逐项可见；路由中断模拟网络故障后同一提案重试成功（模拟故障非业务失败）。邻接版本用例 3 通过。导入 GUI 的提案列表/取消接口未做；`0.13.0` 未完成。

### 2026-10-12 — `0.13.0` S4-B2 导入提案生命周期（后端，复审通过）

- 提案阶段不再预建 active 项目：确认前只有提案、已接受暂存内容与其存储引用，不创建普通项目；`ImportProposalRecord.project_id` 确认前为 null（缺席含义见包域契约），确认成功后填入新项目 id。
- 确认时在同一数据库事务创建新项目身份（名称按快照去重，导入者即所有者）并发布草稿/历史版本/当前配置/对象引用，写提案 applied+project_id；失败全回滚不留半成品，原提案可重试；确认重放返回同一项目。
- 源包与暂存对象由提案登记 `import_proposal` 存储引用，提案存续期间不进清理候选；确认后的引用归属按现有存储生命周期落地。
- 证据：公开上传 201 后项目列表无新增、提案无项目、暂存不在 `safe_cleanup(dry_run)` 候选；确认 201 后列表/详情/草稿/历史恢复/配置值可用；晚阶段注入失败无新项目且同提案重试成功；重放不重复创建。导入 GUI 未做；`0.13.0` 未完成。
- 收口：确认消费提案快照必备键直接读取（上传边界已写入，无静默默认）；删除未应用提案已关联项目的内部复核分支；同一提案并发确认经包域公开领取行锁串行化（锁持有到事务提交/回滚，等候者重读最新 applied 并返回同一项目）。证据：隔离 PG 双事务同时进入 application 确认用例，只生成一个项目且两事务返回同一身份（旧代码一胜一同名 409；非 HTTP 并发）；回滚断言补到注入点新项目 id 的行级消失；顺序重放与哨兵保留。sqlite HTTP 回归另计。
- 测试隔离：PG 并发回归在目标库内自建唯一临时 schema 运行，退出只删已拥有的自有范围；正常用例不碰 public，隔离证明另用唯一自有 schema 作外部诱饵（诱饵原值不变，public 无新增）；建表/清理失败注入证明只清自有范围、settings 恢复、主异常不被替换。
- 实现与收口链已由 Codex 复审并快进合入主线至 `b402d9c`；下列 S4-B1 所记预建项目缺口已由本切片解决。下一步为项目包导入 GUI，`0.13.0` 尚未完成。

### 2026-10-12 — `0.13.0` S4-B1 项目包 2.0 历史依赖往返（后端，复审通过）

- 导入校验失败原因进入标准错误 `params.reasons`，公开上传 400 逐项可见。
- 项目包 `2.0.0`：数据集元数据/文件按数据版本唯一目录；`files.version_configs` 为每个历史版本携带其冻结引用的财务/规划行内容；不保留 `1.x` 解析。
- 确认导入经 application 单事务重建历史依赖行（新编号，含各版本精确来源 Profile，冲突明确拒绝）并形成来源→新 revision/数据版本映射后改写版本引用再发布；当前工作状态按导出实际选择重建；确认只解码消费已接受提案，上传边界外的重复语义校验已删除，写入走 flush 版单事务提交。
- 证据：两组覆盖/规划（0.75/1000 与 0.95/2000）与两份数据（100/1100）公开往返，各恢复对应值，当前状态与源项目不变；旧主版本/缺依赖 400、reasons 非空；包 + 版本恢复邻接 63 通过。
- 收口（与 Codex 复审对应）：确认不再穿透 application 私有写入路径，当前工作状态经 configuration 门面公开 flush 能力发布（上传边界唯一正式校验与合并验证，确认不跑 `from_dict`/合并器/规划域校验）；上传边界新增版本冻结 `effective_finance.profile_id` 与组内 Profile 一致性核对、当前组 Effective 来源核对，以及当前组/历史组包内 Effective 与精确来源合并结果一致性核对（各单项变异公开上传 400+reasons，合并仅在外部输入边界）；删除确认内不可达的缺失分支与未定义 helper 调用，以及已接受内容的内部形状设防与缺失回填；哨兵测试证明确认不触正式解析入口与合并器且值正确，注入失败测试证明本次 DB 写入整体回滚（提案预建状态保留、可重确认；外部 Blob 不在原子断言内）。确认发布的历史/当前 Effective 内容对象登记 `effective_finance_content` 引用（与确认同事务回滚），`safe_cleanup(dry_run)` 候选不含二者。
- 导入 GUI 未做；预建提案项目进列表但无草稿（详情 500）留待生命周期切片；`0.13.0` 未完成。

### 2026-10-11 — `0.13.0` S3-B 应用方案收口 C1/C2/C3（复审通过）

- C1 确认修订接通：每次打开确认框经公开项目查询现读当前草稿修订并展示（不用工作台缓存），请求携带 `expected_revision`（发送前不重读）；确认后草稿被更新则服务端 409，可见冲突，不创建版本、不覆盖新编辑；读取失败可见错误、不伪造、不允许确认，切换或重开后旧读响应不覆盖新操作。
- C2 写请求生命周期隔离：应用飞行中禁用证据选择与确认框关闭/取消（含 Esc/遮罩），完成只由所属飞行解除；服务端成功后刷新始终处理，页面展示过期才按所属关系处理；应用 POST 本身失败时错误可见、原工作状态不变、不重发。
- C3 稳定契约同步：开发者指南公共契约补最小 `apply-result` 请求/响应与来源版本派生/409 语义，`api/projects.py` 路由清单旧补丁措辞同步；旧采用补丁不再称为设备参数差异。
- 证据：新增 Playwright 真浏览器 1 用例通过（打开后并发修订得可见 409 且版本/编辑无损；取消后直接重开现读最新、无假冲突并成功；真实响应持有回传下飞行锁定、Esc/强制重复确认无第二 POST、放行后 v3 成功刷新；应用 POST 500 错误可见、状态不变且不重发；准备读 GET 500 错误可见、零应用 POST、状态不变）；原 S3-B 用例回归通过；后端 `test_results_api.py` + `test_project_api.py` 41 通过；web 构建（`tsc -b`）通过。
- 实现链 `be38239` → `75f22ec` → `3ed3c42` 已经 Codex 复审并快进合入主线；包导入仍未做，`0.13.0` 未完成。

### 2026-10-11 — `0.13.0` S3-B 应用方案写回与派生（复审通过）

- 结果页规划解预览新增“应用方案”：确认框展示来源版本、逐项参数变更与替换影响（当前工作状态被替换、计算后编辑不带入、历史保留），取消零请求，处理中防重复。确认后服务端从任务快照解析来源版本与封存规划解（只收任务引用与解标识，不接受浏览器补丁），在来源版本完整工作状态上写回实例参数（其他参数/设备/连接/配置保留），配置指针按来源恢复语义移动，派生新版本（`reason=apply_result`，父为来源）并切换为当前，同一事务完成；旧补丁写回语义收敛删除，无兼容双轨。无规划解不创建空版本（404），权限/所属/修订冲突可见，写入失败零部分状态。
- 证据：后端应用用例/HTTP 定向测试通过（写回值与保留项、父子关系、计算后编辑隔离与指针恢复、404/403/409、注入写入失败原子性）；Playwright 真浏览器 1 用例通过（双实例唯一最优 50/200 kW 写到正确参数，版本 v3/v4 为当前、来源 v2 不变，模型页参数表单见真值、hp3 未混入，取消零 POST，刷新失败分开报告且不重复应用）；S3-A/C2/C3/S1/S2 相邻回归通过。
- 包导入仍未做；`0.13.0` 未完成。

### 2026-10-11 — 方案应用基线裁决

- 用户确认以计算来源版本派生应用后的新版本，再替换当前工作状态，不叠加计算后的草稿编辑；确认前展示替换影响，历史版本、草稿修订与计算证据保持不变。规则已写入开发者指南，实际应用功能仍待实现与复审。

### 2026-10-11 — `0.13.0` S3-A 真实候选读取/参数预览与历史来源接线复审通过

- 结果页不再用指标键正则反解候选：候选列表严格消费后端 `candidates#index` 真实列表（单解证据显示“暂无候选”，不伪造）；“选择”只记录采用（后端 `select`），确认框与成功提示明确不创建版本、不写回参数；旧 `result_adoption` 路径不再作为新 UI 方案应用依据。
- 新增规划解参数预览：封存解变量 × 同一快照冻结规划变量（名单取回执 `planning.variables`，绑定取同一快照冻结装配正文 `planning.variables` 的 `device_ref`/`parameter`，值与单位沿封存解原样），附单解身份（`SINGLE_SOLUTION_ID=0`，结果契约边界定义）与任务/快照/版本/证据引用；metrics-only 或无解返回空，不伪造候选。
- 结果摘要的项目版本与数据版本只按原快照引用展示（版本 `v{no}`、数据集 `name v{no}`，缺失显示精确引用 id，查询失败可见），不再读取当前最新；删除旧“数据版本非必需失败静默”分支与未用 i18n 键。
- 证据：后端 `test_planning_solution.py` 5 通过；`test_project_api.py` 25 通过、`test_results_api.py` 通过；Playwright 真浏览器 1 用例通过（同类型双热泵实例下界不同，最小化建设费得唯一最优 `hp1_cap=50`/`hp2_cap=200 kW`，GUI 预览与 HTTP 解值同源；改草稿加设备与新数据版本后重进来源/值/快照引用不变）。
- 收口修正：删除封存条目/值单位/冻结绑定的重复形态校验与同名去重，投影直接消费可信字段；正文解析失败与冻结缺失不再伪装成无解（仅无证据包、无 `compute_result` 块、无 solution 为业务缺席）；前端撤掉三个 FromServer 逐字段校核；`result_view` 复用已有材料投影，删除无人消费的重复入口。主结果读取失败不再吞错，失败显示错误条且不渲染候选/预览空态；切换证据包即清理旧预览/来源/选择/确认，迟到响应不覆盖。新增 `result-switch-failure` 真浏览器定向验收（双真实求解 A=50/B=60：切换清理、迟到不覆盖、500 失败可见）与投影缺席用例；既有真实双实例回归仍通过。
- 实际应用方案（S3-B）与项目包导入仍未交付；`0.13.0` 未完成。

### 2026-10-11 — 结果采用与历史来源语义澄清

- 区分记录结果选择与实际应用方案：应用必须写入真实规划参数并生成新版本，不以采用标记替代；参数目标来自原快照中的实例绑定，历史输入来源说明不使用当前项目数据版本。

### 2026-10-11 — `0.13.0` S2 项目版本恢复 GUI 复审通过

- 版本详情内新增“恢复此版本”入口：确认框列出实际影响（草稿替换为该版本内容、财务/规划指针回到冻结状态、新版本原因记为恢复、历史不变），无名称输入、沿后端自动命名；仅明确确认，取消不发送请求；处理中禁用重复提交；失败保留选择可重试；成功刷新列表与项目摘要，列表刷新失败与恢复成功明确区分。
- 复用后端既有恢复端点与用例，后端零改动；恢复范围以 `restore_version` 实际存储为准（新草稿=来源版本内容去命令簿记，四个配置指针原子移动，不倒写历史）。
- 证据：`tsc` 随构建通过；后端 `test_project_api.py` 25 通过（含恢复不倒写历史）；Playwright 真浏览器 3 用例通过（取消零 POST、v1 恢复产生 v3 并经模型页验证草稿实际回滚、处理中不可重复提交、归档 409 拒收无新增版本不切换草稿）。
- 收口修正：删除“当前版本无需恢复”限制，任何已保存版本都可经同一确认恢复（撤回版本后未固化修改的正常业务）；恢复流程等待工作台摘要刷新并展示实际失败，恢复已发生与刷新失败明确区分。新增恢复当前版本与摘要刷新失败两项真浏览器验收。
- 二轮收口：摘要刷新窄契约归 feature model 所有，消除 feature→pages 反向导入；刷新失败用例改为确认前确定性布置下一次摘要 GET 失败，消除与应用回调的竞态。
- 本切片已合入主线；Docker 构建及恢复 5 项、版本历史 3 项浏览器验收通过。结果应用、项目包导入仍未交付；`0.13.0` 未完成。

### 2026-10-11 — `0.13.0` S1 项目版本创建/列表/详情 GUI 复审通过

- 工作台新增“版本历史”入口：从当前草稿创建不可变版本（名称必填、描述可选，原因恒为手动保存），列表展示版本号/名称/创建时间/原因/来源草稿修订与当前版本徽标，详情展示版本元数据（基线快照、币种、创建人/时间），不读取完整模型内容。复用后端既有创建/列表/详情端点与版本应用用例，后端零改动。
- 前端类型按后端版本字典修正（移除版本级时区字段，补基线快照）；版本列表/详情严格消费唯一 `{versions:[...]}`/`{version:{...}}` 契约，失败可见、不回退空列表；归档项目创建拒收展示后端错误。
- 恢复按钮、结果应用、项目包导入仍未交付；详情不声称完整模型内容与完整审计日志。
- 证据：`tsc` 构建通过、mapper 单测 5 项通过、后端项目/契约测试 25 通过 1 跳过、Playwright 真浏览器 2 用例通过（含归档拒收失败路径）。
- 时序收口：详情请求加本地标识守卫，关闭/新选择/项目切换作废旧请求，迟到成功/失败不重开不覆盖；删除本切片新增未用导出与平行响应 DTO；旧代码在新增时序验收中复现失败，修正后 Playwright 三用例通过。本切片已合入主线，`0.13.0` 其余事项尚未完成。

### 2026-10-11 — `0.12.0` 退出复审通过并合入主线

- 已复审的实现与文档通过 `da2f3f7` 快进合入 `master`，保留全部开发与主线指导文件历史；五处文档冲突解决无代码改动，合并分支 Docker 定向 116 项通过。此前真实求解、预测迭代、财务页面、缺席状态与导出验收证据沿用，不重复运行无改动测试。
- 交付覆盖运营全期的一次整体求解与快照冻结、预测阶段二整体重求解、Bundle／回执／结果证据封存；评价期包含建设与运营，按显式付款和发生年维护形成现金流，固定运维与实际使用量运维保留并按年归集，页面和导出消费同一封存评价。
- 已批准范围限制：可选建设叠加正固定建设费仍在公开输入边界明确拒收，不在本财务切片引入选建 MILP；无时间归属的标量全期运维费拒收、不均摊。`Nm³` 未注册为单位词汇现状，不代表限制使用量计费；异常缺席状态的浏览器未覆盖情况见各轮记录。
- `0.12.0` 开发里程碑完成，Roadmap 删除已交付段落，下一目标为 `0.13.0` 项目版本与恢复 GUI。正式产品版本仍为 `0.1.0`，本次未发布、未打标签、未推送。

### 2026-10-11 — 0.12 文档收口及复审通过事实

- T1/T2/T3、标量禁令收口、使用量通用化各轮实现均已通过 Codex 复审（各节标题“待 Codex 复审”的完成时间句为当轮历史状态，现以本条为准），分支 `slice/0.12f4e-pv-temp` 待合并入主线；主线完成标记以合并后的退出复审为准。
- 用户指南同步：评价确认字段（K/N/付款/维护/折现率）以提交对话框类型化确认为准；`baseline-confirm` 为审计记录（确认人/时间/假设字典），页面按钮暂停，不产生评价参数；财务评价为完整现金流一次算出，IRR 为带状态的输出，无最低阈值硬约束。

### 2026-10-11 — 使用量归集通用化（Codex 已复审通过，待合并）

- 财务归集不限能量：`integrate_positive`=`to_si` 流率×步长秒、`sum_positive`=数量 SI 直接求和（公共 `core.units`，与生成器同源），去掉只认 J/W 的能量限定；不做单位白名单、不猜热值、不做跨量纲换算。关税逐点计价同源修正（载体相容仍由装配绑定保证，不扩契约）。
- 装配 `_check_driver_target` 费率量纲一次解析，同时供标量禁令判断与量纲组合使用，并入唯一 `cost_unit_unrecognized` 路径；拒收规则不变。
- Docker 定向：体积两年手算（`m³/h` integrate 与 `m³` sum，不同年度费用；购气体积计费）、燃气锅炉 `m³` 经公开装配→生成器目标系数→年度费用手算同源（219000）、既有 kWh 用例全绿。`Nm³` 未在单位词汇注册，本轮未造别名、不做气体状态转换（现状如实记录）。

### 2026-10-11 — 标量运维禁令装配收口（Codex 已复审通过，待合并）

- 装配公开输入边界按实际消费分量拒收标量 `property`×无时间维度费率被 `period_variable_om` 消费的组合（`ASM-BIND-002`/`period_variable_om_scalar_unsupported`，阻断性）；`upfront_capex`/`annual_fixed_om` 的合法标量驱动与接口时序 `period_variable_om` 全部保留，不全局拒 `property`。
- 删除因此不可达的内部标量运维载体（`PropertyDriverFacts`、时间轴 `property_drivers` 分支与大声失败、worker 组装分支），不新增求解后/快照读取重复校验；`annual_fixed_om`、`maintenance_expenses`、时序使用运维与 `existing` 增量口径均未改动。
- Docker 定向：装配拒收/合法放行 2 项、纯财务接口两年不同量归集、真实求解链（K1N2/K0/存量/全期）24 passed 不倒退；ruff 无新增问题（4 项为基线预存）。

### 2026-10-11 — 运维费用与 0.12 收口范围裁决

- 运维费用分类明确为固定运维费（投产后逐年计取的 `annual_fixed_om` 与按显式发生年扣减的 `maintenance_expenses`）和使用运维费（按实际运行量／发电量逐年归集的 `period_variable_om`）；分类不新增输入字段，使用运维能力全部保留。
- 指导文件明确保留按实际运行量计费、按年直接归集的 `period_variable_om`；禁止无年份标量全期运维金额及自动均摊。年度存量费用使用 `annual_fixed_om`，显式年份维护清单沿用 `maintenance_expenses`，不新增字段别名。
- Roadmap 明确 0.12 保留可选建设正固定费的可见拒收，不扩展选建 MILP；版本完成仍待缺席状态验收与最终代码收口复审，本条不表示实现已完成。

### 2026-10-10 — `0.12.0` 切片 T3：已封存评价的页面/导出收口（Codex 已复审通过，待合并）

**完成时间**：2026-10-10（Docker 定向验证与浏览器验收完成，待 Codex 复审；暂不合并）

**版本进展**：产品版本仍为 `0.1.0`，不宣布 `0.12.0` 完成。本轮只收口已有封存结果的展示与导出：结果页新增“评价现金流（封存）”卡、Excel“财务摘要”表消费同一封存事实、缺块按因说明；未新增财务计算、存储或第二套结果。

#### 更新了什么

- 删 `compute_cases` 中 `period_variable_om.fixed` 不可达分支（triplet 禁止非 upfront 带 fixed）；合法 timeless 存量 driver 仍照常传递、年归属无定义由 finance 大声失败（未猜均摊，未改量纲契约）。
- 封存块回显 `construction_period`/`operation_years`（冻结输入回显，供时轴映射展示）。
- 结果读取同一入口投影：`result_view` 原样返回 `financial_evaluation`，并按可观察事实给出缺块原因（`outcome_not_normal`/`solution_not_requested`/`missing_unknown`），不把所有缺块猜为未请求 solution；不重算、不读最新配置。
- 结果页“评价现金流（封存）”卡：K/N/E、建设总额与付款时点、运营年度分量、`CF[0..E]`、NPV/IRR/回收期与真实状态，金额为封存字符串原样；明确 t=0..K 为建设期、t=K+j 为第 j 年，不把 t=K 当第一年收益；无块时按原因说明，不伪装通过。
- Excel 固定模板“财务摘要”表：封存评价块走专用展平，旧 `financial` 等真实业务摘要仍走通用节渲染（原样保留）；非财务表一律通用渲染。无导出 schema 版本变化（固定模板即代码实现）。
- 导出契约缺口结论：Excel 与项目包均无需新格式——财务块随证据内容字节已在包内，Excel 只需键名对接；已实现，无缺口。
- 契约登记：`contracts.md` 快照节登记结果读取的 `financial_evaluation` 投影与 `financial_absence` 三态；`finance.md` 新增“封存评价块”小节收敛必需字段/金额字符串/状态枚举。无旧形态兼容条款。
- 去兼容：展示层必需字段直接消费（缺件自然失败），仅 IRR/回收期数值为领域允许 null；同一 `t` 可多笔付款（提交边界无时点唯一），前端付款行 key 改用时点+序号。

#### 解决了什么问题

- Docker 真实 HiGHS + 浏览器：K1N2E3（付款 0.6/0.4，同 t=3 两笔维护 1000.00+2500.50）经 UI 确认→提交→完成→结果→导出全链；`CF=[-.6C,-.4C,R1,R2]`、维护合计 `3500.5` 只扣 CF[3]、IRR `no_solution` 在页面与 Excel 一致呈现。
- 下载内容同源验证：真实下载 xlsx 财务摘要表与同一封存事实逐单元格精确对照（标签+对应值+顺序+行数，24 行全等，覆盖 K/N/E/C/币种、付款时点比例金额、每年度全部分量、CF 每个时点净额/贴现/累计/贴现累计、NPV 与 IRR/回收期值和状态；`backend/tests/test_financial_export_content.py` 3 passed）。阴性对照：交换两 CF 行净额 / 错改 K（相同数字仍在别处）时精确对照失败，而旧全表子串命中仍全绿，证明精确性确有提升。
- 纯逻辑定向：封存展平原样与缺块原因 2 项全绿；链/冻结回归见提交报告。
- 缺席浏览器验收（`frontend/tests/e2e/financial-absence.spec.ts` 2 passed，Docker 真实 HiGHS+Worker+Chromium）：A metrics-only 任务正常完成，结果页显示“快照未请求 solution”缺席说明、无封存财务卡/现金流行，HTTP `financial_evaluation=null`/`financial_absence=solution_not_requested`；B 合法 `capacity_limit` pin（`hp_cap >= 10000 kW`，公开装配通过）真实不可行，业务结局“无推荐方案”，结果页显示非正常缺席说明，HTTP 与页面一致。`missing_unknown` 无浏览器场景（不破坏可信封存流程），保留定向派生测试。
- 最小接线修复：冻结快照 `outputs` 为 tuple（合法冻结形态，`protocols.py` 同口径）时 `_financial_absence` 误报 `missing_unknown`，现与 list 同等识别（`test_financial_absence_frozen_tuple_outputs` 红→绿；生产仅此一行分支条件变化）。

#### 明确未做

- 合法 `period_variable_om` 标量 driver 的全期金额如何落年度：未裁决，本轮未处理（仍大声失败）。
- 可选正固定建设费仍可见拒收（独立缺口）。
- metrics-only 缺 solution 时不评价：按因说明，未强改 `outputs`。

### 2026-10-11 — `0.12.0` 切片 T2：评价时间轴现金流接通（Codex 已复审通过，待合并）

**完成时间**：2026-10-11（Docker 定向验证完成，待 Codex 复审；暂不合并）

**版本进展**：产品版本仍为 `0.1.0`，不宣布 `0.12.0` 完成。T2 已实现：同一次真实运营全期解按年归集、K 偏移付款/维护落款、`CF` 长 E+1、NPV/IRR/回收期与明细同源、随证据封存。T3（确认页/结果页/导出收口与浏览器验收）尚未实现。

#### 更新了什么

- 新增纯财务算法 `finance.timeline`：年度边界由运行起始年/分辨率/N 推导；能源按 `price[t]×e[t]` 逐点归集（purchase +/sale −，constant 与 time_series 同语义）；可变 O&M 只归集接口型（按年真实运行结果），存量型不参与年度归集（有传入即大声失败）；C 取已求解 `__upfront_capex` 分量和（固定+线性×优化容量）；年固定 O&M 取已求解年值；付款按冻结比例 `−ratio×C` 落款；维护按发生年扣减；复用既有 `evaluate_project_investment`（显式 E/费率/币种/口径/基年）得 NPV/IRR/回收期与明细。
- Worker 接通：`compute_cases.build_financial_evaluation` 组装冻结事实（快照评价块、Effective、规范装配、物化序列/价格、适配输出业务值），只处理已求解且含 solution 输出的结果，其余不写财务块；`runner` 将结果注入同一 payload，随现有提交单元同事务封存（B4 边界不变）。
- 未调用旧资金流构建器（无默认税率/折旧/融资）；不读最新配置；不重建生成器私有成本公式（单位换算走公共 `core.units`，分量语义以适配输出与财务契约为准）。
- 复审修正（R1/R2/R3）：同年多项维护按年 Decimal 累加扣除，不限制年份唯一；年固定 O&M 与建设总额只计 new 实例（existing 只计可变费与能源，不计沉没费用）；按宪法 §2.6 删除 finance/worker 内部重复校验（提交/装配边界与适配器为权威入口，残缺自然错误可见），删除 `TimelineInputs.maintenance` 死字段；存量型可变 O&M 不参与年度归集（年费率经公开装配不可达，无口径费率年归属无定义），有传入即大声失败，不均摊、不执行；`solution.components` 由适配器保证，缺件自然失败，不补空；`ComputeResult.outputs` 的 Mapping 性由其构造保证，worker 只分支 solution 有无。

#### 解决了什么问题

- Docker 真实 HiGHS 链：K1N2E3（付款 0.6/0.4，C=140000 线性必建）`CF=[-.6C,-.4C,R1,R2]` 且 R1 != R2；同项目 +t=3 两笔维护（1000+2500.50）合计只扣 CF[3]；K0N2 闰年首年 + 必建固定费（C=1150000）全款 t0；存量计费热泵（静态 600kW）运行成功且 C/固定费不含沉没费用；NPV 与明细同源复算；全负现金流 IRR 状态如实为 `no_solution`。纯手算 9 项（边界/符号/归集/精确总额/存量拒断）全绿。
- 相邻回归：全期求解/计算链/worker 链/冻结定向（见提交报告）。

#### 明确未做

- T3 页面与导出收口、浏览器验收未实现；结果页展示与导出格式待 T3。
- 未请求 solution 输出的已求解任务不写财务块：`outputs` 是用户结果物发布选项（`solution`/`metrics`），metrics-only 下解数据未发布，不重解释求解产物（不造第二套解对象）；T3 展示 solution 前提。
- 存量型可变 O&M 年归属无定义，大声失败待裁决，未自行均摊：timeless property 费率虽可装配但无年度规则；`period_variable_om.fixed` 经任何公开输入不可构造（triplet 禁止非 upfront 带 fixed），worker 已删对应不可达分支。
- 可选正固定建设费仍可见拒收（独立缺口）。

### 2026-10-10 — `0.12.0` 切片 T1：建设包含式评价输入/冻结与运行口径切换（Codex 已复审通过，待合并）

**完成时间**：2026-10-10（Docker 定向验证完成，待 Codex 复审；暂不合并）

**版本进展**：产品版本仍为 `0.1.0`，不宣布 `0.12.0` 完成。仅 T1 收口：评价确认输入/冻结与 `operation_years` 运行口径；T2 现金流（K 偏移付款/维护归集、`CF` 长 E+1、NPV/IRR）与 T3 页面导出收口尚未实现。

#### 更新了什么

- 评价确认输入（任务提交边界唯一校验）：`evaluation_years`（E，含建设期）`construction_period`（K，显式非负整数，0 须明写）`operation_years`（N，正整数）`discount_rate`（0..1 比例）`construction_payments`（t 在 0..K，十进制合计精确 1）`maintenance_expenses`（year 对 `CF[year]`，金额十进制定点字符串、币种非空）；须满足 E=K+N，无业务默认。
- 快照 `schema_version` 破坏性升级到 `4.0.0`；复用身份纳入 K/N/E/费率/付款/维护/确认人，排除确认时间；冻结块只在提交边界生成，内部不重验。
- 运行点数/物化/预测/生成器/装配覆盖统一改用 `operation_years`；前端任务表单改为 K+N 输入与付款/维护 JSON，派生 E 仅展示，提交明确关系；幂等键内评价部分只取确定性哈希（原始 JSON 含非法字符必然 422）。
- 维护金额只接受十进制字符串（拒 int/float/bool）；冻结规范化只去指数形态与尾零，不做数值舍入。

#### 解决了什么问题

- Docker 定向：冻结/解析 77 绿（含 K=1/N=2 冻结、付款合计、维护 number 拒收、超默认精度字符串不丢位、非法字段定位）；全期求解相邻回归 11 绿；提交/API/装配/求解器回归 70+219 绿；真实浏览器 `evaluation-empty-gate` 2 绿（含 K1N2 付款 0.6/0.4 + amount 字符串维护二次提交，键合法且 201）与 `config-revision` 4 绿；Ruff 生产零新增。

#### 明确未做

- T2 现金流与 T3 收口未实现；可选正固定建设费保持可见拒收（独立缺口，不恢复分年建设，不猜 epsilon）。

### 2026-10-10 — `0.12.0` 切片 R1/R2：装配重复变量拒收与 MPS 无下界上界修复（Codex 已复审通过）

**完成时间**：2026-10-10（Docker 定向验证完成，Codex 已复审实际 diff 与新测试后通过；暂不合并）

**版本进展**：产品版本仍为 `0.1.0`，不宣布 `0.12.0` 或完整财务链完成；固定费可选建设离散指示、现金流 `CF[0..N]` 与评价指标、建设期字段仍未实现（路线图 0.12-4）。

#### 更新了什么

- R1（装配用户输入入口唯一性）：手写装配入口此前只在配置保存边界检查同一 `(device_ref, parameter)` 唯一性，装配 `check_planning` 缺该规则，重复声明会流入生成器被 `bound_prop` 后写覆盖。现装配边界以同一规则键拒收，诊断 `ASM-PLAN-003`/`variable_duplicate_target`，定位 `planning.variables.{新变量名}` 并携带双方变量名；保存边界检查保留；生成器不新增校验；冻结 artifact 内不检查。
- R2（MPS 无下界有限上界表达）：`write_mps` 曾对 `lower=None` 输出 `FR+UP`，HiGHS 判“BOUNDS 重复定义”丢弃 `UP` 行（前一条目如实记录当时残留，此处标明现已修复，历史不改写）。现输出 `MI+UP`（−inf 下界＋有限上界）；`upper=0` 的纯 `MI` 与两侧无界的 `FR` 不变；只序列化现有模型，不加业务校验；未把设备缺下界改为 0（允许负值的变量语义不变）。
- 文档清理同步：master ebea360 删除 assembly-yaml.md:115 与 finance-yaml.md 原 148 行的逐年在产容量/算术年平均旧规则（主线本来没有这两段，本树不恢复）。

#### 解决了什么问题

- Docker 定向测试：R1 新测试 3 项（重复被拒含定位断言、同实例不同参数签发、同参数不同实例签发）修前红（重复反例签发 artifact）→修后绿，`test_planning_build.py` 17 绿，装配契约/产物/配置修订回归 152 绿；R2 新测试 5 项（writer 文本断言 MI+UP、正上界最大化封顶 5.0 且无 duplicate 警告、负上界封顶 −2.0、下压方向 Unbounded、零上界/两侧无界不回归）修前 3 红→修后 5 绿，provider/adapter/project_model 回归 47 绿；Ruff 零新增；Codex 明确不要求重复全量测试。

#### 明确未做

- 可选建设＋正固定费保持可见拒收（离散语义待实现，不猜 epsilon/最小建设量）；建设期/付款/评价时轴字段未实现（方案另报，只读）；评价年限是否含建设期未裁决（“保持投产后完整运行年数、建设期另计但纳入现金流”建议待用户答复）。

### 2026-10-10 — `0.12.0` 切片：删除分年建设机制，首年建设容量界真实可用（待 Codex 复审）

**完成时间**：2026-10-10（Docker 定向验证完成，待 Codex 复审）

**版本进展**：产品版本仍为 `0.1.0`，不宣布 `0.12.0` 完成；固定成本离散指示、现金流 `CF[0..N]` 与评价指标仍未实现（路线图 0.12-4）；建设期/付款/投产时轴新字段未实现（最小契约提案另报）。

#### 更新了什么

- 删除 `PlanningVariable.year_offset`：出现即未知字段阻断（保存/装配双边界），无兼容分支；同实例同参数唯一键改为 `(device_ref, parameter)`；装配 schema `3.0.0` required 去 `year_offset`；全部示例/样例清理；提交门 `_check_annual_scope` 改为 `_check_build_scope`（必建 `lower>0`＋正固定费常数计一次；可选＋正固定费拒收 `positive_fixed_cost_unsupported`）。
- 生成器落实缺席下界 `0`：建设容量变量缺席下界此前透传 `None`（线性层即 `-inf`），`write_mps` 写出 `FR+UP` 被 HiGHS 1.7.2 判“BOUNDS 重复定义”丢弃 `UP` 行（最小 MPS 实证复现），N=2 真求解曾出现建设 `62.5 > 上界 50` 越界；现缺席下界落实为 `LO 0`，`LO+UP` 为求解器接受的标准形态。固定费路径不消费下界，不受影响。
- 首年建设三场景 N=2 真 HiGHS 求解绿：PV（上界 50→建 50，两年购电 87600/87840kWh）、必建＋90 万固定费（`[10,40]`→建 40、固定费计一次）、热泵（次年峰值 62.5 唯一解）。其中 PV 场景上界低于无约束最优（62.5），是封顶有效的判别性证据；热泵场景上界恰为负荷匹配点，不能单独证明封顶。

#### 解决了什么问题

- Docker 定向测试：`test_planning_build.py`（14，含 `year_offset` 拒收红绿）、`test_project_model.py`＋`test_finance_triplet.py`（69）、`test_assembly_contract.py`＋`test_config_revisions.py`（130）、三首年建设 e2e（3）通过；Ruff 零新增（11 项均为基线）；自建诊断探针已删。
- 旧分年建设/年平均/首次激活等错误方向代码已清理，连续全期求解、预测、价格、PV 温度修复保留。

#### 明确未做

- 设备变量若出现 `(lower=None, upper=U)` 仍会写出 `FR+UP`（同类 writer 陷阱；当前无实例，只报告不修）。
- 热泵场景判别力不足（见上）；零固定费路径不断言完成；建设期契约提案另报。

### 2026-10-10 — 财务时轴裁决：评价期包含建设期与运营期

- 已修订指导文件：`evaluation_years = construction_period + operation_years`，建设期采用非负整数年；运行序列、预测与价格仅覆盖运营期，现金流覆盖建设加运营的总评价期。
- 明确付款比例计划（合计精确为 1，按求解后建设总额计款，不自动均摊）及显式维护／换新支出；加入建设 1 年、运营 2 年的四时点手算例子。
- 本次仅完成目标契约与计划修订，相关输入、快照和财务链实现待验收；`0.12.0` 未完成。

### 2026-10-10 — 建设期口径纠正：首年启动不等于立即投产（master 7537eeb 同步）

- 修订目标契约及 Roadmap：项目首年启动建设，建设期与付款安排明确；总建设成本与支付时点分开，不默认立即投产、全部投资 `t=0` 支付或建设期均摊。
- 保留建设选择／容量及全周期运行优化，不恢复建设年份优化；评价现金流须覆盖建设支出和完整运行期，建设、运行与评价时轴的具体输入契约须先明确。
- 本条纠正下方“首年建设”条目中的立即投产及全部费用 `t=0` 口径；仅完成文档修订，不宣称相关输入或财务链已实现。

### 2026-10-10 — `0.12.0` 切片 F4e：内置 PV 温度单位口径修正（K/°C）

**完成时间**：2026-10-10（Docker 定向验证完成，待 Codex 复审）

**版本进展**：内置 PV 在 25°C 标准辐照下恢复正常发电（此前恒为零）；产品版本仍为 `0.1.0`，不宣布 `0.12.0` 完成；固定成本离散指示、现金流 `CF[0..N]` 与评价指标仍未实现（路线图 0.12-4）。

#### 更新了什么

- 内置目录 `devices/catalog/pv.yaml` 的 `pv_generation` 方程把裸常量 `25` 改为 `stc_reference_temperature` 属性（值 `298.15`、单位 `K`）：方程以降级后 SI 单位求值，环境温度输入虽声明为 °C、代入前已换算为 K，原 `−25` 得 `273.15` 温差、温度因子约 `−0.09`，发电恒为零。同式文档样例 `acme.device.pv.device.yaml` 同步（无代码引用，零风险）。无代码改动、无 Generator 特判、无文法/契约结构改动（方程文法本就不支持小数字面量，`298.15` 写进方程会被 `SYS-CFG-001` 拒收，故必须用属性表达；`device-model-yaml.md` 方程规则补一行 SI 求值口径澄清）。
- 明确未做：e2e 分年测试的 `temp_coeff=0` 保留（现为“不验收温度折减”的场景选择，不再是绕开；注释已更新）；现金流与固定成本建模均未启动；自定义旧模型若照抄 `−25` 仍错（用户模型数据问题，非本切片范围）。

#### 解决了什么问题

- Docker 定向测试：新参考温度测试旧代码红（在产系数 `+0.0926`，机理吻合）→新代码绿（`−1.0`，25°C 零折减）；`test_device_model_v2_catalog.py`（目录全量加载）与 `test_project_model.py` 全文件通过；分年真求解 e2e 按 Docker 实际结果报告。

### 2026-10-10 — `0.12.0` 切片 F4d：年运维固定费拒收项核查与文档口径收口

**完成时间**：2026-10-10（Docker 定向验证完成，待 Codex 复审）

**版本进展**：无代码改动（纯文档切片）；产品版本仍为 `0.1.0`，不宣布 `0.12.0` 完成；固定成本离散指示、现金流 `CF[0..N]` 与评价指标仍未实现（路线图 0.12-4）。

#### 更新了什么

- 第 1 项结论：不新增提交闸门。复核发现财务契约在输入边界已禁止 `annual_fixed_om.fixed`（`finance/triplet.py:274-280`：“固定金额只属 `upfront_capex`，其他分量只有 linear”，`FinanceProfile`/`Effective` 全部公开构造路径经同一校验；既有测试 `test_finance_type_component_requirements:255-259` 已锁定），该组合经任何公开输入不可构造，零建设错计不可达；再加提交闸门将是 AGENTS.md 第 10/11 条禁止的假想防御代码。F4c 条目误称“可公开提交并错计”已在本文件 F4c 条目内显式更正（不改历史版本事实，只注明后来裁决）。正 upfront fixed 既有拒收不变。
- 第 2 项：修正 F4b 遗留的误导表述——静态容量年费恒为恒定年率单次声明是非缺陷（年率须由用户显式乘时长），“N>1 目标中少计”说法已改；文档中反引号 ``N year`` 全部改为“与确认年限对应的具体数字字面量（如 `2 year`）”，免被误当可执行语法（`finance-yaml.md`、`assembly-yaml.md`、本文件 F4b/F4c 条目）。
- 第 3 项（只读；此前“二元变量＋显式上界已充分、无需最小量”的结论错误，现撤回）：精确反例——N=2、`y_0=0`、`y_1=50`、`U_0=U_1=100`，取 `b_0=1`、`b_1=0`：`Σb≤1` 与 `y_k≤U_k·Σ_{j≤k}b_j` 均满足（`0≤100·1`、`50≤100·1`），但固定费被记在第 0 年，真实首次正新增在第 1 年；即便目标含正 `F·Σb`，两种激活年同价，最优解仍可能错年。单年 `y=0、b=1` 同样在约束可行域中，只有特定最小化目标可能把它排掉，不能当成通用契约。连续变量允许任意小正值时，仅上界不能表达 `b⇔y>0` 的精确等价。不把 `lower_bound` 从无条件下界改为建造阈值，不猜 epsilon，不启动固定费 MILP。保留待裁决事项：需用户选择显式最小正建设量/离散容量单位，或改变固定费触发语义。

#### 解决了什么问题

- Docker 定向验证：`test_finance_triplet.py`（含既有 OM-fixed 拒收锁定）与 `test_planning_annual.py` 通过；工作树除 3 个文档文件外无改动。

### 2026-10-10 — `0.12.0` 切片 F4c：年运维费按年值年平均口径修正

**完成时间**：2026-10-10（Docker 定向验证完成，待 Codex 复审）

**版本进展**：年度接管容量的 `annual_fixed_om` 标识符现为各年在产年费的算术年平均（currency/年口径落实）；产品版本仍为 `0.1.0`，不宣布 `0.12.0` 完成；固定成本离散指示、现金流 `CF[0..N]` 与评价指标仍未实现（路线图 0.12-4），见“明确未做”。

#### 更新了什么

- 年度接管容量的 `annual_fixed_om` 线性驱动由“各年在产之和”改为“各年在产之和 ÷ N”（N 为冻结评价年限，恒 ≥1）：标识符为按年值 currency/年，不随计算窗口缩放；用户要全期金额须在目标中显式乘时长（`1 year` 为平均一年金额，写与确认年限对应的具体数字字面量如 `2 year` 为全期金额）；系统不改写目标、不加默认时长、不折现。逐年真实费用留待逐年现金流切片使用各年真实在产，不得把年平均复制为各年。静态（无年度变量）容量保持恒定年费率，分量内部绝不乘 N。无 schema 结构变化，不引入新标识符/兼容路径。
- 契约澄清（仅文档）：[财务 YAML 契约](../developer-guide/zh-CN/formats/finance-yaml.md)「时间口径与分量」与[装配 YAML](../developer-guide/zh-CN/formats/assembly-yaml.md)财务分量标识符处补年平均规则。
- 更正（F4d 复核，本条此前表述有误）：财务契约根本不允许 `annual_fixed_om.fixed`（`finance/triplet.py`：固定金额只属 `upfront_capex`，其他分量只有 linear；既有测试 `test_finance_type_component_requirements` 已锁定），该组合经任何公开输入均不可构造，所谓“可公开提交并错计”不成立；生成器 `_cost_affine` 的无条件 `add_const` 只可能作用于 `upfront_capex.fixed`（年度变量组合已有提交拒收，静态为既有常数路径）。正 upfront fixed 既有拒收保留。PV 设备 `rated_capacity_kwp` 方程按 °C 硬编码“−25”而降级把环境温度换算为 K（`pv.yaml:59` 对 `ambient_temperature[t]`，K 下 25°C 得约 298，负系数；最小修复建议见报告，本切片未动）。

#### 解决了什么问题

- Docker 定向测试：三个旧代码红测转绿（标识符年平均绝对值、`1 year` 平均一年金额、`2 year` 全期金额），一个静态年率锁定测试新旧同绿；其余受影响定向回归与 ruff 按 Docker 实际结果报告。

### 2026-10-09 — `0.12.0` 切片 F4b：年度新增容量真实建模（在产累加）

**完成时间**：2026-10-09（Docker 定向验证完成，待 Codex 复审）

**版本进展**：同一全期模型中分年新建与在产能已真实求解（N=2 真 HiGHS 实证）；产品版本仍为 `0.1.0`，不宣布 `0.12.0` 完成；固定成本离散指示、现金流 `CF[0..N]` 与评价指标仍未实现（路线图 0.12-4），见“明确未做”。

#### 更新了什么

- 每个 `(实例,参数,year_offset)` 是独立年度新增容量优化变量（保留用户声明名与界）；年 k 在产可用容量 `s_k` 为求解派生变量，由每年一条等式定义行钉为 k 年及以前新增量之和，未声明年份贡献 0；年度边界由快照起始年/评价年限/分辨率经既有 `horizon_year_boundary_steps` 推导，不另存事实。宪法五项输入不变。
- 各 step 技术出力上限/设备技术方程引用当年在产变量（容量行与关系降级经 `step→年` 映射）；成本 driver 逐年展开：`upfront_capex` 线性跟随新增年份（各年新增量之和），`annual_fixed_om` 线性按各年在产求和（F4c 起改为年平均，见 F4c 条目）；`period_variable_om` 的容量 property 目标无年度语义，超出首版能力明确拒绝（能量接口路径不变）。未接管 property 与静态路径保持旧行为。
- 正固定成本（`upfront_capex.fixed > 0`）带年度变量的案例在提交边界明确拒收（`positive_fixed_cost_unsupported`，不猜 ε/最小建设量/big-M，有上界也不放行旧常数路径）；F4a 的“缺上界阻断”已被此拒收取代。无年度变量的固定成本实例走既有静态路径。
- 明确未做：固定成本离散投产指示建模、现金流与指标；静态（非年度）容量的年运维费仍为恒定年率单次声明——非缺陷：年率本就须由用户在目标中显式乘时长（`1 year` 为平均/单年金额，与确认年限对应的具体数字字面量如 `2 year` 为两年金额），系统不自动乘 N；逐年现金流留待后续切片；PV 设备 `rated_capacity_kwp` 方程按 °C 硬编码“−25”而降级换算为 K（25°C 得负系数，既有设备模型问题，本切片未动，测试以 `temp_coeff=0` 覆盖绕开；F4e 起目录方程已用 `stc_reference_temperature` 属性修正，e2e 的 `temp_coeff=0` 转为不验收温度折减的场景选择）。
- 多年财务目标口径已由 F4c 按裁决实施（年平均，见 F4c 条目）；未接管静态容量仍为恒定年率单次声明（非缺陷，见上）；本切片不宣称多年财务目标已正确，见报告。

#### 解决了什么问题

- Docker 定向测试：旧代码精确红测（提交通过但首年购电 87600≠438000，次年变量覆盖首年的假全期成功）与新代码绿测（首年购电 438000、次年 87840、次年建设 50kW，N=2 真 HiGHS 17544 步）；生成器结构红→绿（在产定义行、逐年容量行、驱动展开）；正固定成本有/无上界均拒收，固定为零/缺席不受影响；其余受影响定向回归与 ruff 按 Docker 实际结果报告。

### 2026-10-09 — `0.12.0` 切片 F4a：年度新增容量公开契约（year_offset）

**完成时间**：2026-10-09（Docker 定向验证完成，待 Codex 复审）

**版本进展**：年度变量输入契约已建立（保存/提交边界核对实证），但生成器仍用单值建模、不可执行分年求解；产品版本仍为 `0.1.0`，不宣布 `0.12.0` 完成；分年真实建模、固定成本离散指示、现金流 `CF[0..N]` 与评价指标仍未实现（路线图 0.12-4），见“明确未做”与 F4b 条目。

#### 更新了什么

- `PlanningVariable` 新增必填 `year_offset`（整数 `>= 0`，0 为评价期首年；年份是变量索引，不是预先选定的投产年份）：核心契约缺失/非整数（含布尔）/负数一律拒绝；`to_dict` 携带，旧无该字段内容不再恢复（无兼容分支）。
- 用户保存边界（N 未知）：规划领域层核对同实例同参数同一年份唯一（`PROJ-PLAN-003`，`save_planning_config` 经此阻断）；`0..N-1` 范围不在本层。
- 任务提交边界（N 已知）：装配闸门按冻结评价年限核对 `year_offset ∈ 0..N-1`（越界 `ASM-PLAN-003`/`year_offset_out_of_range`），缺席 N 的非提交调用不受影响；固定建设成本为正（`finance_type.upfront_capex.fixed > 0`）的 costed 实例变量缺显式容量上界阻断（`missing_required_upper_bound`，不猜 ε/最小建设量/big-M），`fixed` 缺席或为零不要求上界；目标函数仍是用户显式输入，不新增隐式目标。
- 版本化载体：不新增独立字头（规划从不是独立文件；版本由既有规划修订行 + 装配 `3.0.0` 承载，快照经规范装配文本冻结规划节，年度边界仍由冻结起始年/年限/分辨率推导，无重复列）；手写装配结构解析与 `assembly-3.0.0.schema.json` 同步要求 `year_offset`；园区有效样例与无效样例、受影响测试夹具同步。
- 明确未做：固定成本离散投产指示建模、生成器消费年度变量（在产容量/出力上限/目标分年形态）、现金流与指标；GUI 无规划编辑面，前端无改动。

#### 解决了什么问题

- Docker 定向测试：核心契约（缺失/布尔/字符串/小数/None/负数拒绝、往返）、保存边界唯一性（重复阻断、跨年/跨参数通过）、结构边界（缺字段/字符串年份阻断）、提交边界（N=1 通过与越界阻断、N=2 次年通过、无 N 跳过、固定为正缺上界阻断/有上界通过、固定为零免上界）通过；受影响的装配/配置/链路回归按 Docker 实际结果报告。

### 2026-10-09 — `0.12.0` 切片 F3：时变能源价格全期逐点计价

**完成时间**：2026-10-09（Docker 验证完成，待 Codex 复审）

**版本进展**：时变价格逐点计价已实证（N=2 两年不同电价真求解与手算一致）；产品版本仍为 `0.1.0`，不宣布 `0.12.0` 完成；分年投产/固定成本、财务逐年归集与指标仍未实现（路线图 0.12-4），见“明确未做”。

#### 更新了什么

- 新增 `ies.price-series@1.0.0` 价格 CSV 契约（`step,price` 两列，`step` 从 0 连续，价格为有限 Decimal，正/零/负均可；上传时不要求已知项目年限）；`time_series.ref` 明确为存储不透明 `oid`（随机对象 ID），Profile/Overrides 只存 `ref` + `series_meta`，不内联价格值。
- 同数据集上传口按文件自描述识别价格文件并落规范 CSV，质量报告给出 `price_object_id` 供 `ref` 填写；任务提交时读冻结对象实字节做唯一一次覆盖/声明元数据核对（实长/分辨率/单位），缺失或不一致一律 400 `TASK-REQ-017`；`constant` 价格无对象，不参与核对。
- Worker 把计费绑定实际引用的时变价格读冻结对象物化进第三项价格区（`MaterializedSet.prices`，按 `price_id` 索引；无引用即跳过）；`complete_materialized` 透传价格区；第四项 `EffectiveFinanceConfig` 只保留语义定义/`ref`/`meta`。Generator 不读 DB/路径，不建五项包装层，不改宪法。
- `_tariff_affine` 改为逐点 `price[t]×e[t]`：`constant` 同一逐点语义；`time_series` 逐点相乘后按方向记账（`purchase` 为 `+`、`sale` 为 `−`），价格正/零/负按财务契约自然通过（负价按方向反转，不钳零）；未知价格类型仍明确拒绝。发生器门禁放行绑定的 `constant`/`time_series`（未绑定条目不触发）。

#### 解决了什么问题

- Docker 定向测试：价格解析/拒绝码 9 项、上传 `oid`、提交实长/缺失核对、Worker 物化（引用/跳过/缺失自然失败/损坏可见/透传）、逐点组装（购/售正零负符号）、门禁（时变接受/未知拒绝）通过；N=2 真 HiGHS 求解（17544 步）购电分量 589478.4 CNY 与手算 `0.7×E1+0.35×E2` 一致（E1/E2 取自解变量独立计量），售电 `constant` 零流量分量为 0，总目标吻合；平均价/单年价先聚合变体均被手算值排除。
- 明确未做：分年投产/固定成本、财务逐年归集与评价指标（仍属 0.12）；售电时变价格端到端实证（端到端只覆盖购电时变 + 售电 constant，售电时变只到组装单测；负荷项目无电源，绑定售电出口只会得零流量分量）。
- 负价语义：按权威财务文档（`modules/finance.md:50` 与 `formats/finance-yaml.md:294-306`：价格允许正/零/负，`purchase` 负价分量为负、`sale` 负价分量为正，自然反转，不钳零）实现；历史 F3 验收条目“负价分量为 0”效力低于上述两处文档，不采用。组装单测（购/售正零负逐点系数）与 Worker 负价透传单测覆盖。

### 2026-10-09 — `0.12.0` 切片 F2 收口：全期一次整体求解 + 空序列时域 + 2.1.0 字头

**完成时间**：2026-10-09（Docker 验证完成，待 Codex 复审）

**版本进展**：基础长时域一次求解已实证（N=2 跨闰年真求解与空序列全期建模），完整 `0.12` 全期优化未闭环；产品版本仍为 `0.1.0`，不宣布 `0.12.0` 完成；时变价格计价、分年投产/固定成本、财务逐年归集与指标仍未实现（路线图 0.12-4），见“明确未做”。

#### 更新了什么

- Generator 第三项改为已完成物化的集合（`MaterializedSet` 携快照顶层已确认 `evaluation_years`，`pending_predict` 为空；五项输入不变，不新增第六输入）；求解域步数一律由基线起始年/分辨率与集合年限推导，删除空序列单年回退（含旧 `point_count_for_year` 单年路径）。
- N=2 跨闰年真求解：常量/重复输入之外，`data_full` 年度差异输入一次求解 17544 步，两年服务能量各等于其年度输入；零预定义绑定但有时域耦合（SoC）的项目同样建全期模型/Bundle，跨年耦合约束行可查。
- 设备数据文件统一 `2.1.0` 字头，旧 `2.0.0` 以 `DATA-META-003` 拒绝，不建双轨解析；公开样例、上传路径、测试与诊断文案同步。
- 删除物化侧 `data_full` 长度运行期复核及专用测试（提交闸门 `csv_full_length` 为唯一边界，宪法 §2.6）。

#### 解决了什么问题

- Docker 定向测试：门控签发/17544 点物化/N=2 真求解（123 秒级）/空序列全期建模/旧字头拒绝通过；既有后端套件回归通过（3 项基线失败未动）。
- 明确未做：时变价格计价、分年投产/固定成本、财务逐年归集与评价指标（仍属 0.12）；`data_predict` N=2 多轮真求解实证（机制已通，多轮逐轮重建全周期模型，仅缺 N=2 实证）；`data_full` 页面声明入口暂未提供（文件可按 2.1.0 上传，建模页只提供 `data_repeat`/`data_predict` 声明）。

### 2026-10-09 — `0.12.0` 切片 F1 修正：评价确认顶层类型化 + 快照冻结 + 前端空值门禁

**完成时间**：2026-10-09（Docker 验证完成，待 Codex 复审）

**版本进展**：`0.12.0` 实现切片 F1 的修正；产品版本仍为 `0.1.0`，不宣布 `0.12.0` 完成；全周期整体求解（序列/生成器多年物化、多年财务归集、Docker 多年端到端算例）仍未实现，见“明确未做”。

#### 更新了什么

- 评价确认改为顶层类型化任务输入：任务提交以顶层 `evaluation` 字段提交（任务域 `EvaluationInput` 唯一解析，不再从宽泛任务参数字典读取）；`TASK-REQ-015` 仍为缺失/形态非法的唯一码；折现率按宪法 §7.3 收紧为 `0..1` 比例口径。
- 删除 `TASK-REQ-016` 多年阻断：评价年限接受 `>= 1` 连续全期（与全期连续时域目标一致）；多年提交直达快照冻结，不静默按单年运行。
- `CalcSnapshot` 评价确认块移至顶层必填冻结列（年限/折现率/确认人/确认时间），不再混入封闭 `CalculationConfig` 正文；复用身份含确认人（防错归）、不含确认时间（服务端写入时间每次不同，纳入将使复用永不命中）。
- 提交边界覆盖核对直接复用装配闸门本次实际消费的不可变财务快照，不再按引用二次解析（删内部重复验证）。
- 删除旧公开 `point_count_for_baseline(resolution, leap_year)`（闰否改由年份内联推导）与歧义的单年 `step_count` 属性（起始年单年点数只用 `point_count` / `point_count_for_year`，全期点数走 `horizon_*`）。
- GUI 空值门禁：新建项目起始年、提交任务评价年限/折现率留空一律拒绝（不再经 `Number('')` 静默变 0）；折现率输入框按 `0..1` 校验；提交走顶层 `evaluation` 字段。

#### 解决了什么问题

- Docker 定向测试：提交闸门/快照顶层冻结/复用身份/覆盖核对/基线推导定向用例通过；Docker Playwright 非画布 GUI 验收通过（起始年与评价确认空值拒绝）；既有后端套件与前端 `tsc` 随契约更新。
- 明确未做：全周期整体求解仍依赖后续 F 切片（序列 `materialize_*` 与生成器仍按起始年单年物化/求解、财务多年归集与指标、`data_full` 全期语义、多 `data_predict` 全期重求解、Docker 多年端到端算例）；开发库需重置（快照表新增非空 `evaluation` 列，旧库无升级回填，与既往列删除同例）。

### 2026-10-08 — `0.12.0` 切片 F1：基线起始年 + 提交评价确认 + 快照 3.0.0

**完成时间**：2026-10-08（Docker 定向验证完成，待复审）

**版本进展**：`0.12.0` 首个实现切片；产品版本仍为 `0.1.0`，不宣布 `0.12.0` 完成；多年整体求解（`data_full`、分年投产固定成本精确建模）仍未实现。

#### 更新了什么

- 项目计算基线以创建时必填 `start_year`（公历整数年）取代 `leap_year`：项目创建 API、版本冻结、装配 `3.0.0`（`2.0.0` 文件不再接受）、设备数据 `data_repeat` 周期、财务 `series_meta`（删除年份字段，只留分辨率/全期点数/单位）、计算物化与生成器点数推导逐年按公历确定闰否，无旧字段兼容、无默认值。
- 全周期点数与年度边界由 `start_year` + 提交时确认的 `evaluation_years` + 分辨率推导（`horizon_point_count` / `horizon_year_point_counts` / `horizon_year_boundary_steps`）。
- 计算任务提交须在 `config.evaluation` 中显式确认 `evaluation_years`（正整数）与 `discount_rate`（有限非负数），缺失或形态非法 → 400 `TASK-REQ-015`；多年（≠1）→ 400 `TASK-REQ-016` 显式阻断，不静默按单年运行。
- 确认人/确认时间由服务端写入并随 `evaluation` 块冻结进计算快照；快照升 `3.0.0`，复用身份包含年限/折现率（折现率不同即新快照；确认人/确认时间只存档、不参与复用判定）。
- 时变价格全期覆盖（点数等于全周期总点数）改在任务提交边界核对（400 `TASK-REQ-017`），装配只核对序列分辨率一致。
- GUI：新建项目必填起始年；提交任务新增“评价确认”栏（无预填默认值）；用户指南同步。

#### 解决了什么问题

- Docker 定向测试：基线/推导/提交闸门/快照冻结/覆盖核对定向用例通过；既有后端套件随契约更新。
- 明确未做：多年整体求解与 `data_full`、分年投产固定成本首次正新增的精确建模（进入该切片前单独报告，不自设 epsilon）；`0.12.0` 路线图其余条目；B6。
### 2026-10-10 — 财务指导文件：建设投入与运行期换新口径澄清（master 36f6916 同步，内容与原提交一致）

- 保留固定建设费首次正新增年份计一次、容量建设费跟随新增年份的目标契约；明确同年建设／投产、年初支付的年度口径，不引入建设期均摊或默认支付计划。
- 明确运行期维护／换新按发生年份进入现金流、扩建仍属建设投入，以及初始投资口径简单回报率与完整现金流评价的区别；修正 `CF[0]` 投资支出的负号。
- 本次仅完成指导文件澄清，不代表换新计划输入或财务链实现已交付；`0.12.0` 仍未完成。

### 2026-10-10 — 规划范围修订：首年建设、全周期运行（master 45a751f 同步）

- 已按用户裁决修订装配与财务目标契约及 Roadmap：本课题统一项目首年年初建设，优化建设选择和容量，不求解建设年份；移除年度新增变量要求及示例年度索引。
- 固定建设费与容量建设费统一计入 `t=0`，未选建实例不收固定建设费；中期扩建另立计算课题，维护换新仍按发生年进入完整现金流。
- 本条替代此前分年建设目标及下方建设年份归属的指导口径；仅完成文档修订，相关代码／测试清理与财务实现待验收，`0.12.0` 未完成。

### 2026-10-03 — `0.12.0` 切片 B5-3 公开上传 device-data step 格式：识别→校验→规范落盘→全链可用

**完成时间**：2026-10-03（上传边界识别校验、规范落盘与 Docker 公开全链验收完成）

**版本进展**：`0.12.0` 预测链上传闭环切片；产品版本仍为 `0.1.0`，不宣布 `0.12.0` 完成；目标类型语义契约、评价年限/折现率确认、多年财务仍未实现。

#### 更新了什么

- 上传入口按 `# schema: ies.device-data` 标记识别 step 文件（无标记与异构标记仍走原通用时间戳路径，不误判、不改行为）：复用 `parse_data_file_v2` 做元数据/表头/行宽/方言校验，只补上传边界必需规则——文件分辨率与上传参数一致、step 自 0 连续、每格非空有限数值、每数据列有 `unit.<列>` 声明；阻断即 400 `DATA-VAL-001` 信封（已有诊断码，无新码）。
- 落盘为规范 step CSV（元数据逐行保序 + `step,<列>` 表头 + `repr` 数值行，LF 无 BOM），以 `file_kind=data` 存入版本数据文件，可被装配绑定核对与序列物化直接消费；不是通用时间戳别名。版本字段/单位/质量报告按 step 语义如实记录（`build_data_quality_report_v2`），接口/设备/模式/路径的绑定上下文核对仍由装配负责，上传不臆断。
- `resolution` 表单保持必填且须与文件内 `# resolution` 一致；`fields` 表单因文件自描述而不适用（已注记）。

#### 解决了什么问题

- Docker 公开全链（零域级 crafting）：HTTP 上传 step 历史 → 项目绑定 → 任务提交 → 真实 HiGHS 运行 → 证据，预测值即上传历史末值；15 项上传拒绝矩阵（版本/模式/键/连续/数值/单位/分辨率/空文件/注释/首列/异构回退）全部按码拒绝，另有识别与正向落盘断言。
- 通用时间戳上传未退化：`test_dataset_api` 21 passed 与基线一致（15 项 fixture setup errors 与基线逐字一致，预先存在，与本切片无关）。

### 2026-10-03 — `0.12.0` 切片 B5-收口 B：上传 UX（UI 模式 + 未知 schema 拒绝 + fields 警告）与浏览器验收

**完成时间**：2026-10-03（Docker 定向验证与 Playwright Chromium 验收完成）

**版本进展**：`0.12.0` 预测链上传 UX 收口切片；产品版本仍为 `0.1.0`，不宣布 `0.12.0` 完成；目标类型语义契约、评价年限/折现率确认、多年财务仍未实现。

#### 更新了什么

- 上传对话框按所选文件头进入 step 自描述模式（分辨率只读取文件值，字段描述与 UTC 偏移隐藏；`offset` 仍可选传，后端忽略）；通用时间戳文件保持原路径不变。后端为唯一权威，UI 只做展示与请求组装。
- 未知 `# schema` 标记上传即 400 `DATA-META-003` 可见拒绝（原“无标记才走通用”分支收紧，不再静默按通用解析）。
- step 文件随附 `fields` 表单声明不再静默忽略：记一条非阻断 `DATA-FILE-005` 警告（诊断可见），不参与校验。
- 文档：用户指南区分两种上传路径与排错，开发者格式契约新增“公开上传”节（识别→边界规则→拒绝码→落盘语义）。
- 时序收口：文件头判定抽为 `uploadHeadScan`（世代守卫 + 失败显式上报），判定完成前提交按钮禁用且 `submit` 设防，新选择作废旧读取，读取失败报可见错误不再静默回退 generic；`upload_head_scan.test.mjs` 11 项回归。
- 读取失败作废本轮文件：头判定状态机（`empty/pending/ready/failed`）为提交唯一判据，`failed` 下按钮与 `submit` 内守卫一致阻断（不再按 generic 组装），只有重选并成功判定才可恢复；状态机与失败→重选场景有定向回归。
- 清空选择同时作废进行中判定（`invalidate` 复用现有机制，未新增抽象），旧读取迟到不再重建 step 模式；删去无生产调用的 `reset` 事件分支。
- 边界收口：`materialize_predicted_series` 删除内部重复验证（算法↔目标类型 `supports` 校核与参数 `Mapping` 复核，已分别由提交闸门 `TASK-REQ-014` 与配置冻结入口覆盖），保留缺资源可见失败与 `resolve_predictor` 精确引用解析；删对应测试期待与无用 import。

#### 解决了什么问题

- Docker 定向验证：后端上传矩阵 20 passed、`test_device_data_upload` 全绿、ruff 全绿；Playwright Chromium 真实浏览器验收（`device-data-upload.spec.ts`）：step 文件自描述上传成功且通用文件原路径上传成功，控制台零错误（占位配置消除 `config` 404-as-absence 噪声；通用路径要求模板 7 列齐全，缺列阻断为基线行为，验收按模板供数）。
- 明确未做：目标类型语义契约（P1 修订提案已复审不批准：不以 load/flex_load 测试样例限死 naive，类型透传保留，待有真实类型语义需求再设计，不实施）；多年财务/折现率；B6。

### 2026-10-03 — `0.12.0` 切片 B5-2b 公共预测能力：naive 确定性预测 + 阶段二收敛循环

**完成时间**：2026-10-03（预测能力、阶段二循环与 Docker 提交→执行→证据链验收完成）

**版本进展**：`0.12.0` 预测链的公共能力切片；产品版本仍为 `0.1.0`，不宣布 `0.12.0` 完成；评价年限/折现率确认、多年财务仍未实现。

#### 更新了什么

- 新增预测算法 descriptor 与独立原子注册表（精确引用选择，未注册即明确不可用，不回退）：首个内置 `ies.predictor.naive@1.0.0`（末值携载，全确定性，种子只追溯不参与计算；接受任意目标类型，目标类型不透明透传，不建类型注册表）；组合根在 API 与 Worker 上下文同时装配该目录，执行面五件齐备。
- 提交相容核对：算法未注册 → 400 `TASK-REQ-013`；算法不支持绑定目标类型 → 400 `TASK-REQ-014`。
- 计算链新增预测阶段：快照恢复后经公开 predictor 物化完整 `data_predict` 全周期序列（与 `MaterializedSeries` 同一类型进 Generator 五项输入），训练产物字节、最终轮预测序列字节与回执（目标类型/算法/参数、特征目标顺序、训练输入/目标真实引用、种子、输出序列引用）随提交同事务密封，训练产物与序列对象引用回填进回执。
- 阶段二（`data_predict` 多于 1 个必进）：每轮以上一轮统一结果重建预测目标→重建模型→真实求解，再以相邻两轮预测序列最大绝对差按配置容差收敛或达最大迭代数（上限为总求解轮数，阶段一计第 1 轮；多目标时上限小于 2 提交即 400 `TASK-REQ-012`，不允许跳过阶段二求解）；0/1 个目标阶段一即权威；载荷新增 `phase2_solve_rounds`，`prediction_rounds` 与 `solve_rounds` 恒等。
- 复审修正：初版阶段二在增量收敛时直接跳出、不求解本轮（与“每轮求解”规范冲突），已改为先求解后判收敛；naive 的 `accepts_any_target_type` 只是结构不透明透传，不宣称多目标类型语义支持（类型语义契约待定，见未做项）。
- 多轮证据链：阶段一与非最终中间轮的 Bundle 文件、回执、声明原始输出、训练产物与预测序列字节随最终提交同事务封存（`round_history` 组按轮前缀区分）；最终轮不重复封存，其 `rounds` 条目直接引用顶层最终组同一对象（无双份对象）；载荷 `rounds` 按轮次列出回执/manifest/文件引用（附各节所在密封组）并标明最终权威轮；最终轮各组即权威结果，无中间轮终态、无第二权威结果。
- 顺带修复 B4 潜伏缺陷：固定资源读取把规范文本字符串身份一律送 oid 通道，整数主键查不到（此前无序列端到端，从未触发）；数字串转回整数主键，非数字串走 oid 通道。

#### 解决了什么问题

- Docker 提交→执行→证据链（非完整用户端到端）：单目标直通完成（训练产物/序列可按引用取回），双目标必进阶段二、每轮真实求解后收敛（2 预测轮/2 求解轮/差值 0）；随上一轮结果变化的测试 predictor 耦合验收（3 轮 3 解、三轮目标值两两不同、终差独立重算一致、封存字节同最终轮输入一致；naive 自身忽略 previous，不冒充该验收）；未知算法提交即 400，上限为 1 的多目标提交即 400。
- 明确未做：多轮产物只密封最终轮（中间轮可追溯性留后续）；目标类型语义契约未建（允许的时间/自回归/外生协变量、目标类型注册表、descriptor 按类型能力声明、装配协变量绑定字段均待定，需用户裁决，不自行臆造）；上传 device-data step 格式缺口仍在（版本字节由域级创建，见 B5-2a 日志；当前测试不含公开上传路径，不称完整用户端到端）。

### 2026-10-03 — `0.12.0` 切片 B5-2a 数据序列来源声明入口：params 字典形态 → 装配绑定

**完成时间**：2026-10-03（声明入口与门控级验收完成）

**版本进展**：`0.12.0` 预测链声明入口切片；产品版本仍为 `0.1.0`，不宣布 `0.12.0` 完成；公开预测能力、阶段二循环、评价年限/折现率确认、多年财务仍未实现。

#### 更新了什么

- 设备声明 `params` 中命中预定义接口的字典形态成为数据序列来源声明入口：`{"mode": "data_repeat", "dataset_version_id": int}` / `{"mode": "data_predict", "dataset_version_id": int, "target_type": str}`；路径由构造器按版本合成（`data/ds{vid}.data.csv`），声明方不拼路径；标量 constant 形态不变。
- 形态不符（未知模式、非整数版本、缺 target_type、多余键）一律转换阻断；装配结构阶段严格判别联合覆盖全部绑定形态，领域阶段不重复设防。
- 门控级验收：声明 → 全管线签发 → 绑定冻结 `content.object_id` → 物化全周期序列（8760 点可追溯）。

#### 解决了什么问题

- 此前经 API 草稿无法声明任何数据序列来源（构造器只处理标量，S2c 入口缺失），data_repeat/data_predict 绑定不可达；本切片补齐该入口。API 端到端仍需上传支持 device-data step 格式（当前上传只收通用时间戳格式，门控只认 step 格式，探针证否互通），属独立上传格式切片，不在此验收。

### 2026-10-03 — `0.12.0` 切片 B5-1 预测输入冻结：配置↔装配双向匹配 + 多目标收敛必填

**完成时间**：2026-10-03（提交闸门与定向测试完成）

**版本进展**：`0.12.0` 预测链的第一个切片；产品版本仍为 `0.1.0`，不宣布 `0.12.0` 完成；公开预测能力、阶段二循环、评价年限/折现率确认、多年财务仍未实现。

#### 更新了什么

- 任务提交闸门新增预测输入冻结核对（`_check_prediction_inputs`）：配置 `predictions` 每个目标必须命中装配 `data_predict` 绑定，否则 400 `TASK-REQ-010`；装配每个 `data_predict` 绑定必须被配置覆盖，否则 400 `TASK-REQ-011`；绑定多于 1 个且 `convergence` 为空 → 400 `TASK-REQ-012`（0/1 个时收敛可空，直通阶段一）。
- 冻结载体不变：目标/算法/参数随计算配置 revision 文本冻结，绑定声明与资源引用随规范装配文本与数据集版本冻结，复用身份已含全部上述输入；无新列、无迁移、无第二套资源清单。
- 未匹配绑定的 predictions 从执行期失败前移到提交期拒绝；`target_type` 取值语义与算法相容性留待 B5-2（算法 descriptor）。

#### 解决了什么问题

- 配置预测目标与装配绑定脱节、缺算法绑定、多目标缺收敛三类输入不再流入执行期；Rule B/C 的 API 端到端随 B5-2 真实预测项目补齐。

### 2026-10-03 — `0.12.0` 切片 B4 真实计算链：冻结快照 → HiGHS 求解 → 同事务证据封存

**完成时间**：2026-10-03（切片实现与 Docker 真实任务端到端验收完成）

**版本进展**：`0.12.0` 的首条真实计算 Worker 纵向链；产品版本仍为 `0.1.0`，不宣布 `0.12.0` 完成；预测阶段二、评价年限/折现率确认、多年财务仍未实现。

#### 更新了什么

- Worker 常驻 daemon 拥有长 attempt 编排，短事务命令归 `application.worker`：冻结快照五项直接恢复（无包装、无缺省）→ generator 生成 Bundle（配置 seed 缺省时烘焙快照冻结有效种子，消费冻结精确 executor/result adapter 引用，失配求解前明确失败）→ HiGHS runtime 真实求解 → result adapter 解释 → 同一数据库事务封存 Bundle/声明输出字节并注入描述子、创建证据与引用、完成任务；数据库中的对象元数据/引用/证据/任务终态一次提交，外部 Blob 落盘不参与原子提交。
- fenced/cancelled 分流：fenced 回执丢弃结果、不报取消、不写终态，回执判定后才写 execute 进度；租约隔离永不走取消路径；Worker 不直接 commit/rollback 或写 ORM。
- `compose` 新增同统一部署配置装配的 `compute_worker` 常驻服务；隔离 Docker/Compose 环境验证其启动且实际领取 API 提交任务。
- 收口修正：提交单元由三次提交并为一次（引用挂接失败整笔回滚，无已完成缺引用与孤立元数据）；wave3b 计算桩补执行面哨兵并断言 Worker 收到同一执行面。

#### 解决了什么问题

- 首条真实链跑通：Docker 内 HiGHS 实任务端到端通过（提交 → 领取 → completed/`normal_completion`，证据字节可按描述子无损取回）。
- 旧链三事务分裂、fenced 误报取消、fenced 回执产生执行进度写回的问题已消除（有定向回归锁定）。

### 2026-10-03 — `0.12.0` 切片 B 统一部署配置：TOML 单一权威 + 公开表单初值

**版本进展**：`0.12.0` 的统一部署配置切片；产品版本仍为 `0.1.0`，不宣布 `0.12.0` 完成；Worker 真实执行、评价年限/折现率确认、多年财务等留待后续；计算 Worker 仍拒启动。

#### 更新了什么

- 新增 `backend/deploy/pies.toml`（镜像内 `/app/deploy/pies.toml`，可挂载覆盖）：API 与各 Worker 非秘密应用运行参数唯一权威（并发槽、会话、存储阈值、限流、配额、求解策略上限 172800s/16GiB/8核/断网/64文件/512MiB、HiGHS 默认允许、环境变量空、新建表单时间初值 43200s）；程序内、Compose 环境变量与前端均不复制。
- `Settings` 仍是唯一类型化入口：编排/秘密/角色走 `IESPLAN_` 环境，应用运行值只从部署文件装配（环境不得覆盖）；缺文件、非法 TOML、未知节/键、缺必需项一律在进程启动入口明确失败。`DeploymentPolicy` 后续由该入口值装配，本轮不提前保留仅测试调用的执行链抽象。
- 删除无生产调用的 `task_timeout_hours = 8`，消除隐藏超时截断已允许求解的风险；测试用 600 秒夹具未动。
- 新建表单时间初值经 `GET /api/deployment/defaults` 公开读取（取不到明确报错，不冒充正常空白）；已保存 revision 与快照不受部署配置变动改写。
- 收口修正：空白表单改为同一次 load 等待部署初值后原子填入，失败明确报错（加载失败横幅）且无迟到覆盖用户编辑（e2e 路由拦截覆盖失败与迟到时序）；`IO_SLOT_CAPACITY = 2` 程序常量删除，IO 并发槽迁入同一 TOML/Settings（`[worker] io_slots`），两处 `ensure_slots` 消费者取同一值；部署输入边界一次性正数/非负约束（槽数、限流窗口/上限、会话 TTL、存储阈值/配额、solver 资源上限、表单初值，executable allowlist 非空），非法输入启动即失败。

#### 覆盖优先级

显式构造传入 ＞ `IESPLAN_DEPLOY_CONFIG_FILE` 挂载文件 ＞ 包内默认文件；秘密与容器编排信息仍走部署环境。

### 2026-10-02 — `0.12.0` 切片 B 设备输入冻结：快照按装配实例冻结设备数学贡献

**版本进展**：`0.12.0` 的设备输入冻结切片；产品版本仍为 `0.1.0`，不宣布 `0.12.0` 完成；Worker 真实执行、评价年限/折现率确认、多年财务等留待后续；计算 Worker 仍拒启动。

#### 更新了什么

- 任务提交装配闸门在同一次设备解析中，按装配实例（`devices.<inst>.definition.id` 唯一确定类型，未知类型仍阻断）构建设备数学贡献，冻结为快照非空 `device_models`（`{instance_id: contribution dict}`），复用身份包含贡献；`modeling` 新增已封存贡献的纯结构恢复（`contribution_from_dict`/`ast_from_dict`，不重跑方程校验）。
- Worker 后续只能从快照恢复贡献，不得读取当前 `devices` 目录，不得在内部交接重跑校验或增加 hash/完整性复核。
- 提交后修改设备目录只影响新快照，历史快照输入不变（有测试锁定）。
- 收口修正：新增必填 `device_models` 属破坏性 schema 变化，快照 schema 版本按宪法 §5.3 升主版本为 `2.0.0`（与未来产品 `1.1.0` 无关）；`contribution_from_dict` 对封存必备字段直接取值（无兼容默认）并按同一规范字节恢复 `canonical_text`；闸门已保证的 definition/文档直接使用，不重复校验不断言。

### 2026-10-01 — `0.12.0` 切片 A3：快照剩余依赖冻结（tolerances 清理、schema_version、adapter/executor 引用）

**版本进展**：`0.12.0` 的第三个切片；产品版本仍为 `0.1.0`，不宣布 `0.12.0` 完成；tolerances 清理、schema_version、executor/result adapter 精确引用冻结已随本切片完成；评价年限/折现率独立确认流程、Worker 执行载荷切换、多年财务等留待后续。

#### 更新了什么

- 删除计算快照的 `tolerances` 死字段/列及创建、读取、复用比较透传：容差唯一权威是计算配置正文的 `convergence`（已随正文冻结），不再设第二份。
- 计算快照新增非空 `schema_version`（固定 `1.0.0`，宪法 §7.1/§7.7）：创建时显式写入，复用身份包含版本；未正式发布，无旧库升级/回填脚本（空库直建）。
- 提交边界经组合根已发布的生成器目录解析并冻结配套 `result_adapter` / `executor` 精确引用（复用身份包含二者）：未知生成器引用（含旧 `ies.algo.*`，不隐式映射）→ 400 `TASK-REQ-007`，求解器不在兼容清单 → 400 `TASK-REQ-008`，执行器非唯一 → 400 `TASK-REQ-009`；只做引用解析，能力门禁仍归生成时。示例与测试引用收敛到 `ies.generator.highs_milp@1.0.0`。

### 2026-10-01 — `0.12.0` 切片 A2：任务提交绑定配置 revision 并冻结进快照

**完成时间**：2026-10-01（切片实现与验收完成）

**版本进展**：`0.12.0` 的第二个切片；产品版本仍为 `0.1.0`，不宣布 `0.12.0` 完成；Worker 执行载荷切换、多年财务等留待后续。

#### 更新了什么

- 计算类任务提交须在 `config` 中明确引用本项目已保存配置（`config_revision` 正整数）：后端精确解析该 revision 行正文，在同一提交事务中冻结进任务快照（含来源 revision/项目身份 `config_ref`），后续改配置不影响既有快照；缺失或形态非法 → 400（`TASK-REQ-006`），查无（未保存/超出现有/跨项目）→ 404，不回退草稿/默认/空字典。
- 快照复用与幂等以实际冻结输入为准：不同 revision 永不复用同一快照；同幂等键命中返回同一任务；`task_params` 保留任务级参数，不覆盖配置正文。
- 任务页恢复四类提交入口：对话框展示所引用的 revision，提交携带实际 revision；任务详情展示快照所用的配置 revision。

#### 解决了什么问题

- A1 暂停的 GUI 新建入口恢复可用，且不再存在“用新配置提交”的假象：所见 revision 即冻结 revision。
- 旧草稿 calc_config 不再参与快照正文来源，杜绝静默提交与所示配置不符的旧快照。

**预检对齐（Codex 裁决 (a)）**：预检曾拒绝一切未在注册表声明的参数键（含装配层认可的需求常量），与提交时装配门禁（`ASM-BIND-001 missing_binding`）形成双门禁死锁，含负荷项目无法走完端到端提交。本切片按装配契约对齐预检：仅允许已注册 descriptor 中 `type=predefined` 的接口名以有效数值标量作 constant 显式来源（bool/非数值/非有限 → `PARAM-UNIT-002`，越界 → `PARAM-RNG-003`）；未知键仍拒绝，非 predefined 接口名不放宽；不新增 S2c 数据集列映射。浏览器验收已恢复为真实端到端：GUI 保存配置 → 提交成功 → 任务详情展示冻结 revision。

**幂等收口**：提交幂等键改为“逻辑签名 + 本次提交一次性随机段”——每次明确发起的新逻辑提交（对话框打开）换新键，同一提交的网络重试复用原键；参数变更或项目版本变化不再误复用历史任务。重复提交提示仅按逻辑签名作 UX 提示，不充当幂等身份（幂等身份由后端按完整键裁决）。

### 2026-10-01 — `0.12.0` 切片 A1：计算配置收敛为不可变 revision

**完成时间**：2026-10-01（切片实现与验收完成）

**版本进展**：`0.12.0` 的首个切片；产品版本仍为 `0.1.0`，不宣布 `0.12.0` 完成；任务引用绑定留待 A2。

#### 更新了什么

- 计算配置页改为 12 字段 revision 编辑器：首次打开为空白表单（无默认值、不预填精度/时间限制）；保存走 `PUT {calculation_config, expected_revision}` 自有链乐观锁，成功返回新 revision；409 冲突保留表单编辑不覆盖，由用户主动重载；422 展示错误信息。
- 未保存配置时项目校验报告错误级阻断（`VALID-CONFIG-001`，无默认配置可用）；计算、规划优化、不确定性分析、批量分析四类任务新建在 GUI 暂停并明示待 A2 绑定后开放，既有任务列表查看、取消、重试不受影响。
- 本切片不含：任务对配置 revision 的引用与冻结（A2）、评价年限/折现率输入、Worker 执行载荷切换。

#### 解决了什么问题

- 旧自由形态配置保存能力已替换删除：可信响应直接映射、不补默认值；保存失败保持原表单，不返回旧数据灌入。
- 新配置不再假称用于任务：任务页去掉“revision 即配置 id”映射与携带，阻断静默提交与所示配置不符的旧快照。

### 2026-10-01 — `0.11.0` Application 用例与 API 边界

**完成时间**：2026-10-01

**版本进展**：完成 `0.11.0` 开发里程碑；不改变产品版本（仍为 `0.1.0`），下一开发目标为 `0.12.0`。

#### 更新了什么

- 项目、数据、配置、任务、结果、导出六族对外用例各有明确 application 所有者（`application.projects` / `datasets` / `configuration` / `tasks` / `results` / `packages`）；事务只由用例层提交或回滚，repository 只 flush、使用 savepoint 或返回错误；API 不直接查询 ORM 模型或导入跨模块内部实现，只处理传输 DTO、认证/授权、请求作用域会话传递和 HTTP 语义。
- 任务提交幂等键必填（含结果 check 入口透传必填键、同键 replay 返回同一任务）；删除无键快照去重分支、恒假 duplicate 标记与相关契约残留；`metrics` 以公开入口暴露结果域所需的纯类型与函数，移除架构门禁旧白名单。
- 新增独立 HTTP 契约测试 `tests/test_http_contract.py`（11 项，专用开关独立进程运行）：只经公开 HTTP 准备数据与断言响应，覆盖标准错误信封、成功包装键、状态码与关键权限/幂等语义，不导入 ORM 或领域私有实现；旧 `test_protocol_baseline.py` 改称为集成/静态门禁测试，删除与新套件同义的重复断言，保留独有错误路径与门禁覆盖。
- 本里程碑不含：多年财务评价的年度真实运行组织与快照冻结、Worker 执行载荷切换（均属 `0.12.0`）；有证据结果成功路径的真实执行仍走集成层，不为 `0.11.0` 补 stub。

#### 解决了什么问题

- HTTP 层只做传输适配：事务所有者唯一且可追溯，repository 不自行提交，API 不直接查询 ORM 模型或穿透跨模块内部实现。
- 契约测试层与集成层分离：独立 HTTP 契约测试只经公开接口准备数据和断言响应，不用 ORM 夹具冒充，也不用 stub 提前验收 `0.12.0` 能力。

### 2026-09-29 — `0.10.0` ResultAdapter 与统一结果

**完成时间**：2026-09-29

**版本进展**：完成 `0.10.0` 开发里程碑（其中的 ResultAdapter 契约与注册切片见 2026-09-28 条目）；不改变产品版本（仍为 `0.1.0`），下一开发目标为 `0.11.0`。

#### 更新了什么

- 首个受支持求解器 `ies.solver.highs@1.7.2` 结果适配：状态映射、声明输出、非有限值拒绝、业务单位反向换算（金额守币种），自报时间限制明确报错。
- 无 API、数据库、Worker 的真实契约链：campus 装配经公开入口生成 Bundle，真实求解垫片执行并签发回执，适配器解释为统一结果，目标值经 MPS 独立复算一致。
- 基本财务评价（项目投资口径）：评价输入以 finance 独立显式契约接受（评价年限、折现率，无默认）；纯评价输出逐年明细与 NPV、IRR、静态/动态回收期，指标与明细同源。
- 单次求解声明财务分量：generator 在 Bundle 中声明与目标同一展开路径的分量仿射式，适配器用同一次真实解求值发布；计费绑定只发布与价格方向一致的后缀（购电为正、售电为负），不支持的财务情况明确拒绝；两份独立真实求解经同一建设方案断言后做评价一致性验收。
- 本里程碑不含：GUI、产品级多年运行编排、评价输入快照冻结、结果导出、旧 IRR 状态枚举命名对齐（多年编排与快照冻结由 `0.11.0`/`0.12.0` 承接）。

#### 解决了什么问题

- 求解器输出解释与业务结果分离：结果适配只凭 Bundle、回执与声明输出，不读取当前项目或最新 provider。
- 财务分量有合法单次求解来源：分量由生成器声明、适配器按声明求值，finance 保持纯计算，不猜算、不复制单年结果、不虚构基线。

### 2026-09-28 — `0.10.0` ResultAdapter 契约与注册切片

**完成时间**：2026-09-28

**版本进展**：`0.10.0` 的首个可验收切片（完整里程碑见 2026-09-29 条目）；产品版本仍为 `0.1.0`。

#### 更新了什么

- 发布独立的 ResultAdapterProvider 描述符与原子注册表，按固定的精确版本引用选择适配器，缺失、重复或不可用时明确失败。
- 将统一 `ComputeResult` 升为 `ies.compute-result` `2.0.0`：分别表达技术执行状态与数学状态，并通过 `bundle_id`、`receipt_id` 指向计算包和唯一执行回执；移除与任务域耦合的业务结局字段。
- 明确七种既有回执状态在结果技术状态中的归属；具体 HiGHS 输出解析和单位换算尚未进入此切片。

#### 解决了什么问题

- 结果适配器具备独立版本身份与完整发布边界；计算结果不再用单个含糊状态混写执行事实、数学结局和任务业务结局，且能精确追溯到一次执行。

### 2026-09-27 — `0.9.0` SolverRuntime 与受控执行

**完成时间**：2026-09-27

**版本进展**：完成 `0.9.0` 开发里程碑；不改变产品版本（仍为 `0.1.0`），下一开发目标为 `0.10.0`。

#### 更新了什么

- 发布 ExecutorProvider、`SolverRuntime` 与 `ExecutionReceipt` 公开契约，执行器经独立原子注册表发布，心跳缺失/过期/身份错配即原子拒绝。
- runtime 只执行 Bundle 中 allowlist executable ID 与参数数组：无 shell 启动、空白基线环境、工作目录独立、输入只读、输出按 manifest 声明核对（路径/数量/总量）。
- 覆盖取消、fencing、超时、可信 OOM（实际 SIGKILL + cgroup oom_kill 窗口增量才标定）、异常退出与日志独立限长及截断事实；正常/失败/停止 attempt 签发可解释回执，仅无法建立可信事实的基础设施错误抛出。
- 首个受支持求解器为精确 `ies.solver.highs@1.7.2`：正式 campus Bundle 经预配置隔离 runner 成功求解，无手写 manifest 与 fake 求解器。
- 隔离 runner 为部署时预配置的单长驻串行容器：非 root 身份、默认断网（命名空间仅 lo）、只读根、cap_drop 全丢弃、no-new-privileges、CPU/内存/进程数硬边界；Worker/Runner 经交换卷文件 IPC，不挂 Docker Socket；心跳携带启动已证明的执行器精确引用、可执行文件集合与应用边界事实并精确核对。
- 资源事实分 `applied`（容器 cgroup 边界）与 `observed`（oom_kill 增量）两层记录，不伪造逐 attempt 峰值内存；不声称每 attempt 独立 cgroup。
- 本里程碑不做 ResultAdapter（`0.10.0`）；API/Worker/bootstrap/compose 最终组合根接线仍留 `0.12.0`。

#### 解决了什么问题

- 通用受控执行边界从零建立：同一执行器引用同时支持本地受控进程与隔离 runner 两种部署形态，调用形状与过程结果语义一致，不回退、不猜测。
- 求解进程的真实隔离由部署边界实施并给出 Docker 集成证据：断网、非 root、无凭证、无 socket 挂载、硬边界、OOM 证据、取消/超时无孤儿、长驻串行复用无泄漏。

### 2026-09-25 — `0.8.0` 设备纯技术契约、GeneratorProvider 与 Solver Bundle

**完成时间**：2026-09-25

**版本进展**：完成 `0.8.0` 开发里程碑；不改变产品版本（仍为 `0.1.0`），下一开发目标为 `0.9.0`。

#### 更新了什么

- 设备模型、设备数据、装配一次切换到纯技术 `2.0.0`，删除 `1.0.0` 草案及其迁移与兼容路径；项目候选模型“校验成功后才分配 `_N` 编号并原子保存”。
- 独立 `CalculationConfig` 在计算包生成时选择 generator、solver、精度、选项、种子和输出请求；装配中不存在计算选项。
- `constant`/`data_repeat` 按项目基线物化全周期连续 `step`；`data_predict` 完成值以统一 `MaterializedSeries` 进入，未完成预测目标只作为待处理引用保留，不能冒充完成序列，需要即输入不完整。
- 首个 `ies.generator.highs_milp@1.0.0`：确定性项目级线性模型与 MPS writer、完整 Solver Bundle（manifest + 输入文件字节）、原子注册与组合根显式接线。
- 本里程碑不执行 solver；预测训练与任务编排不属于 `0.8.0`。

#### 解决了什么问题

- 规范装配到求解器输入的转换收敛为确定性纯生成边界：相同五项输入与 provider 版本产生逐字节相同的 Solver Bundle；生成器不访问数据库、网络、对象服务或进程环境，不启动 solver。

### 2026-09-13 — 后端依赖架构收口

**完成时间**：2026-09-13

**版本进展**：不改变产品版本，下一开发目标仍为 `0.8.0`。

#### 更新了什么

- 业务动作收敛为完整应用层用例：配置、校验、模型、版本读与上传配额流程的授权与业务步骤已收入用例内，
  路由只做传输适配；重复的组合授权实现已删除，授权能力唯一。
- Worker 按运行时序调用应用层分阶段命令，删除默认成功与占位成功；失败语义由各领域所有者显式返回。
- 用户名/邮箱与幂等键规则回归各自领域契约，通用正则收归核心公共能力；证据结构校验与结果摘要归结果领域所有。
- 删除指南否决形态的职责回流门禁与已失效的扇出门禁；删除已无生产者的空哨兵集合及其测试；删除已失效的职责清单文档。
- 静态架构门禁通过；门禁只保留当前检查与稳定允许项说明，检查语义不变。

### 2026-09-13 — `0.8` 开发前，后端解耦第一阶段收口

**完成时间**：2026-09-13

**版本进展**：完成后端解耦第一阶段（旧依赖消除）；完整依赖方向收敛见本页顶部“后端依赖架构收口”条目；不改变产品版本，下一开发目标仍为 `0.8.0`。

#### 更新了什么

- application 对 `iesplan.services` 零导入；旧 `services` 包删除；application 无裸表/裸 SQL；Worker 不再调用 commit/rollback，领取、续租、进度和提交等每次短事务由 `application.worker` 命令拥有，长时 attempt 的运行编排由 Worker 拥有。
- 各领域纵向收敛到唯一所有者：任务/结果/队列、项目/模型/包、配置/数据集、身份/审计的规则与 persistence 经领域公开门面消费，application 只做跨域编排与事务。
- 计算未实现时显式返回结构化失败（`failed` + `TASK-SOLVE-001`），不再误判为 `lease_rejected`；`test_full_business_chain` 已按此拆分。
- storage 不再反向依赖 audit，对象管理审计由 `application.objects` 用例在成功路径记录；幂等键正则收归 `iesplan.core.patterns`，API 的 `models.common` 豁免删除。
- Docker 全量测试 1454 通过、零失败。

#### 解决了什么问题

- application 直调旧 service、裸表穿透、Worker 持有事务、双实现并存、计算失败被租约错误遮蔽等偏离全部消除；`0.8` 计算只需实现新计算边界，不再穿透旧代码。

### 2026-09-11 — `0.6.5` 组装前置契约与装配输入口径

**完成时间**：2026-09-11

**版本进展**：完成 `0.6.5` 开发里程碑并合入 `master`；不改变产品版本，下一开发目标为 `0.8.0`。

#### 更新了什么

- 发布 `FinanceProfile`、`FinanceOverrides`、`EffectiveFinanceConfig` 与 `PlanningConfig` 契约，并以不可变 revision、对象引用和审计回执固定项目与版本使用的配置。
- 固定装配输入的项目基线、来源模式和连续 `step` 口径；`constant`、`data_repeat`、`data_predict` 的计算阶段物化留待后续计算链路。
- 退役装配前的序列物化、引用替换及旧预测旁路，清理不再需要的兼容和重复内部校验。

#### 解决了什么问题

- 规划与财务计算不再各自形成配置快照，项目版本能够复现同一份有效配置和装配输入引用。
- 装配阶段只固定经过公开边界校验的输入，计算阶段负责序列物化，避免装配前隐式重采样、补齐或替换模型引用。
- 删除旧路径和重复校验后，配置、装配与后续计算阶段的职责边界清晰。

### 2026-08-30 — 项目计算基线前置契约

**完成时间**：2026-08-30

**版本进展**：不改变程序版本；完成 `0.6.5` 组装前置阶段的项目计算基线切片，不提前进入 `0.8.0`。

#### 更新了什么

- 新增只包含 `resolution`、`leap_year` 和 `scenario_mode` 的不可变 `ProjectBaseline` 契约，提供规范化 JSON、结构化诊断和全周期点数推导。
- 新项目创建必须显式提交三项基线字段；项目和项目版本通过 ID/revision 固定基线，项目包导入时在用户输入边界校验基线。
- 新增存量项目迁移：按 `1h`、非闰年、`single` 回填基线，并删除项目及项目版本上的旧 `fixed_utc_offset_minutes` 字段；Postgres 增加基线不可变触发器。

#### 解决了什么问题

- 计算序列不再把项目级时区偏移当作共同计算口径，后续序列预备和装配可以使用唯一、可复现的项目基线。
- 缺少基线或非法枚举会在创建和导入边界显式阻断，不会静默使用默认值或发布不完整项目状态。

### 2026-08-25 — 账号管理一级入口与剔除项目共享类伪需求

**完成时间**：2026-08-25

**版本进展**：不改变程序版本；属于 `0.8.0` 开发方向的界面与契约整理。

#### 更新了什么

- 新增一级导航“账号管理”页（`/admin/users`），账号管理从“系统设置”内迁出，并新增管理员重置用户密码（签发临时密码、强制下次登录修改、全部会话失效）。
- 剔除项目列表的“复制项目”“转移所有权”“共享成员”以及工作台的“管理员访问授权”切换（含后端端点、服务函数、`projects.admin_access` 列与相关包装键）。
- 项目共享方式收敛为“导出项目包 → 对方导入”，项目包不含账号与权限信息，导入者即新项目所有者。

#### 解决了什么问题

- 管理员入口过深，人员权限管理能力难以被发现。
- 复制/转移/共享/管理员授权属于过度设计，与“项目包导出导入”共享方式重复且引入复杂授权状态。

### 2026-08-24 — 项目许可证调整

**完成时间**：2026-08-24

**版本进展**：不改变程序版本；本次 GitHub 发布的源码许可由 GNU GPL v3 调整为 Mozilla Public License 2.0（SPDX：`MPL-2.0`）。

#### 更新了什么

- 根目录和 Python 后端分发包改用 Mozilla 官方 MPL 2.0 许可证全文。
- Python 项目元数据增加 `MPL-2.0` 许可证声明，README 明确显示许可证名称、SPDX 标识和版权归属。

#### 解决了什么问题

- 消除仓库许可证文件、README 和 Python 包元数据之间可能出现的许可信息不一致。
- GitHub 与后续 Python 构建产物可以识别统一的 `MPL-2.0` 许可证。

### 里程碑摘要

| 完成时间 | 版本进展 | 更新了什么 | 解决了什么问题 |
| --- | --- | --- | --- |
| 2026-10-01 | `0.11.0` | 六族用例归属与事务边界收口，独立 HTTP 契约测试层落地 | API 只做传输适配，事务所有者唯一；契约与集成测试分离，多年真实运行与快照切换留 `0.12.0` |
| 2026-09-29 | `0.10.0` | 首个 HiGHS 结果适配、真实契约链、基本财务评价与单次声明分量 | 求解输出解释与业务结果分离；财务分量有单次求解合法来源，多年编排与快照冻结留后续里程碑 |
| 2026-09-27 | `0.9.0` | 发布执行器/运行时/回执契约与原子注册，隔离 runner 受控执行精确 HiGHS 1.7.2，覆盖取消/超时/可信 OOM 与输出边界 | 通用受控执行边界落地，求解隔离由部署边界实施并有 Docker 证据；结果适配与 Worker 接线留后续里程碑 |
| 2026-09-11 | `0.6.5` | 发布财务/规划公共输入契约，固定项目与版本配置引用及装配输入口径，退役装配前物化与旧预测旁路 | 使规划与财务计算共享可复现的有效配置，明确装配与计算阶段边界并消除旧双轨 |
| 2026-08-24 | `0.6.0 → 0.7.0` | 发布规范装配契约、统一入口校验和不可变装配产物，并接入任务、快照与 Worker | 消除旧 Checker 旁路和可变装配输入，Worker 信任已签发产物而不重复校验 |
| 2026-08-24 | `0.5.0 → 0.6.0` | 发布设备数据文件契约、唯一 CSV 规范化器和目录迁移回执 | 消除时间轴、单位、缺失值、数值精度和 GUI/包内数据处理不一致的问题 |
| 2026-08-24 | `0.4.0 → 0.5.0` | 发布设备模型契约、稳定 ModelCommand ID 和深度不可变 descriptor | 消除公开模型中暴露函数/模块/宿主机路径，以及旧 YAML 无法稳定复现的问题 |
| 2026-08-23 | `0.3.0 → 0.4.0` | 收窄对象存储公开边界，清理路径与引用计数泄漏 | 使业务层不再依赖存储内部实现，避免主机路径进入 DTO、审计或错误响应 |
| 2026-08-23 | `0.2.0 → 0.3.0` | 统一错误信封、不可变诊断、无证据语义和协议/架构门禁 | 消除裸 `detail`、空数据静默降级、可变诊断和端点协议漂移 |
| 2026-08-22～2026-08-23 | `0.1.0 → 0.2.0` | 加固会话、下载、任务结果、管理员操作、对象回收、配额与不可变审计 | 修复 CSRF、越权读取/下载、误删、立即物理清理、资源滥用和内部信息泄漏风险 |

### 0.7.0 开发里程碑 — 规范装配产物

**完成时间**：2026-08-24

**版本进展**：开发里程碑由 `0.6.0` 推进到 `0.7.0`；已合入 `master`，尚未正式发布。

#### 更新了什么

- 发布 `ies.assembly` `1.0.0` 机器可读 schema、唯一规范化器 `ies.assembly.canonical@1.0.0`、合法/非法样例和稳定 `ASM-*` 诊断码。
- 规范化过程固定键顺序、UTC 时间和有限数值表示，输出紧凑 JSON + LF，资源使用对象 ID/revision 引用。
- 统一手写装配与 GUI 项目导出的四阶段校验入口；成功只签发不可变 `ValidatedAssemblyArtifact`，其中包含规范文本和确定性 `ValidationReceipt`。
- 新增 GUI 项目导出构造器和旧 `AssemblySpec` 一次性迁移；旧算法/容差配置显式映射为固定版本的 generator、solver 与 options。
- 生产任务在创建 `Task` / `CalcSnapshot` 前经过统一装配入口；快照固定规范文本、校验回执和依赖引用，Worker 直接加载并解析固定依赖。

#### 解决了什么问题

- 关闭 `services/tasks._assembly_gate` 直接调用旧 `check_graph_inputs`、绕过新校验入口的生产路径。
- 不再把可变 `AssemblySpec` / `CheckResult` 或旧 YAML 当作新计算的持久输入，避免校验后内容被改变或无法复现。
- 装配入口阻断 schema、业务规则或依赖引用错误；Worker 对已签发产物不重复校验。
- 拒绝宿主机路径、可执行字段、未固定精确版本和无法唯一映射的旧配置；迁移失败不产生半迁移状态。
- 装配诊断码改为核心静态登记，装配模块不再通过导入时副作用修改核心注册表。

#### 迁移与兼容影响

- 旧装配迁移器、迁移回执和运行期兼容路径已退役，不保留新旧双轨。
- 新快照以规范文本、校验回执和精确 ID/revision 引用为执行依据。

### 0.6.0 开发里程碑 — 设备数据文件契约

**完成时间**：2026-08-24

**版本进展**：开发里程碑由 `0.5.0` 推进到 `0.6.0`；已合入 `master`，尚未正式发布。

#### 更新了什么

- 发布 `ies.device-data` `1.0.0` schema 与唯一纯函数规范化器，统一 CSV 元数据、UTF-8/LF/RFC 4180 方言、时间轴、单位、数值和缺失值规则。
- `fixed_offset` 必须声明固定 UTC 偏移，`periodic` 必须声明周期；timeline 必须严格递增、无重复并与分辨率对齐。
- 数据列在用户导入边界与固定 revision 的设备模型核对，规范输出按模型声明顺序排列。
- GUI 上传、手写 CSV 和包内 profile 读取共用同一规范化入口；内置负荷目录迁移到新格式并生成 `migration-receipt-0.6.0.json`。

#### 解决了什么问题

- 消除依赖机器时区/夏令时、时间戳模式宽松、时间轴元数据与实际数据不一致造成的非确定性。
- 消除浮点精度丢失、NaN/Inf、区域化数字、公式、非法缺值以及解析失败后静默补零或变空集。
- 消除 GUI 上传与包导入使用不同入口校验逻辑的问题。
- 未知设备模型、版本不精确、必需列缺失、单位量纲不一致和数组长度错误现在返回稳定阻断诊断，而不是 500 或静默接受。

#### 迁移与兼容影响

- 内置 `electric_load`、`heat_load`、`cooling_load` 数据行保持不变，仅补充标准元数据并在写回前全量校验。
- 后续装配使用项目路径内 CSV 引用，不依赖上传时的临时文件名。

### 0.5.0 开发里程碑 — 设备模型契约

**完成时间**：2026-08-24

**版本进展**：开发里程碑由 `0.4.0` 推进到 `0.5.0`；已合入 `master`，尚未正式发布。

#### 更新了什么

- 曾发布 `ies.device-model` `1.0.0` 开发草案；该草案及其 schema、迁移和兼容路径已退役，现行契约为 `2.0.0`。
- 设备 YAML 从 `type_id` / `function` 迁移为 `schema`、`device`、`parameters`、`ports`、`data_inputs`、`states`、`model_commands` 和 `extensions`。
- 可执行实现改由稳定的 `<command-id>@<exact-version>` 解析；命令到实现的映射只存在于组合根和 modeling provider 内部。
- 公开 descriptor 深度不可变；标准 profile 通过 `get_profile_columns(type_id)` 门面读取。

#### 解决了什么问题

- 公开设备描述不再暴露函数、包、模块和宿主机路径，业务代码不再依赖 Python 实现细节。
- 拒绝无法映射的旧 `function`、未固定命令版本、错误 `value_type` 与枚举/默认值组合，避免迁移后语义漂移。
- descriptor 中嵌套 list/dict 统一冻结，解决调用方可修改公共契约对象的问题。
- 修复 0.5.0 descriptor 使用 `MappingProxyType` 后，0.6.0 数据输入消费者无法读取 `time_series` 的合并兼容问题。

#### 迁移与兼容影响

- 旧设备 YAML 必须一次性迁移到 `ies.device-model` `1.0.0`；不能唯一映射的记录明确失败，不做静默 fallback。
- 旧 `standard_csv_path` 和实现路径不再属于公共 descriptor。

### 0.4.0 开发里程碑 — 存储公开边界

**完成时间**：2026-08-23

**版本进展**：开发里程碑由 `0.3.0` 推进到 `0.4.0`；已合入 `master`，尚未正式发布。

#### 更新了什么

- `ObjectHandle` 公开字段移除 `storage_path` / `ref_count`，业务模块只通过 `iesplan.storage` 门面传递 `ObjectId`、`ObjectHandle` 和 `ObjectOwner`。
- 包导入不再写入 `ImportProposal.source_path`，改由 `source_object_id` 与导入提案 revision 提供追溯。
- reconcile 审计、dry-run 报告、健康 DTO 和错误信封不再包含内部绝对路径。

#### 解决了什么问题

- 消除业务层对本地文件路径、引用计数和具体存储适配器的耦合。
- 消除主机路径通过公开 DTO、审计、健康检查或异常响应泄漏的问题。
- 替换对象存储实现时，不再需要改变业务层公共契约。

#### 迁移与兼容影响

- 调用方必须使用对象 ID、revision 和 owner 关系完成访问与追溯，不能读取内部存储路径或引用计数。

### 0.3.0 开发里程碑 — 错误与协议契约

**完成时间**：2026-08-23

**版本进展**：开发里程碑由 `0.2.0` 推进到 `0.3.0`；已合入 `master`，尚未正式发布。

#### 更新了什么

- 所有非 2xx 响应统一为包含 `code`、`message_key`、`severity`、`blocking`、`params`、`location`、`fix_hint_key`、`ref_ids` 的标准错误信封。
- `Diagnostic` 改为深度不可变公共值对象，并提供 `replace()`、`with_context()` 和可序列化的 `to_dict()`。
- 系统模型新增 `has_graph`，结果新增 `evidence_status`；缺少证据包时明确返回 `no_evidence` 或 `RES-MISS-003`，不再伪造空结果。
- 配置、数据集和 FastAPI 请求体校验统一错误信封与阻断语义。
- 新增公共协议基线和静态架构门禁，锁定错误路径、成功包装键、Core 依赖方向、跨模块私有导入和 API/ORM 边界。

#### 解决了什么问题

- 前端不再同时处理裸 `detail`、自定义错误对象和标准信封。
- 消除“无模型/无证据”被表现为空数组或空卡片的静默降级，防止用户把缺失数据误认为有效零结果。
- 消除诊断对象在跨层传递时被修改的问题。
- 新增端点或重构模块时，测试会阻止协议包装和架构边界继续漂移。

#### 迁移与兼容影响

- API 客户端必须读取标准 `error` 信封；诊断明细位于 `params.diagnostics`。
- 依赖空数组表示“无证据”的调用方必须改为判断 `evidence_status` 或处理明确的 404。

### 0.2.0 开发里程碑 — 安全与管理防护

**完成时间**：功能实现于 2026-08-22，文档与验收记录于 2026-08-23 收口。

**版本进展**：开发里程碑由 `0.1.0` 推进到 `0.2.0`；已合入 `master`，尚未正式发布。

#### 更新了什么

- 为 Cookie 会话的 POST/PUT/PATCH/DELETE 请求增加 Origin/Referer CSRF 校验；Bearer 客户端和只读请求保持兼容。
- 下载令牌增加对象存在性、项目引用和当前用户权限校验；任务结果查询增加项目—任务归属校验；`/api/readyz` 对外隐藏内部异常。
- 管理员转移项目、解锁任务和删除账号增加确认、影响范围预览、签名确认令牌和目标账号约束；项目删除要求精确项目名或非空原因。
- 对象清理改为默认保留 7 天的软删—恢复—到期清理流程；新增 pending、restore、purge 和 reconcile 收口。
- 新增全局 IP 限流、用户/项目上传配额和 dataset 元数据白名单。
- PostgreSQL 为 12 张关键不可变表建立禁止 UPDATE/DELETE 的触发器和权限约束；计算配置保存写入脱敏审计。

#### 解决了什么问题

- 修复浏览器会话 CSRF、伪造下载令牌跨项目取对象、猜测 `task_id` 跨项目读结果等第三方攻击面。
- 防止管理员误转项目、误解锁任务、未预览即级联删除账号，以及仅凭布尔值误删项目。
- 防止孤儿对象清理后立即不可恢复，并降低误清理造成永久数据丢失的风险。
- 防止上传滥用、畸形元数据进入系统，以及健康探针泄露内部路径、凭证或堆栈。
- 关键审计、快照和版本记录由数据库层阻止修改或删除，避免只依赖应用层约定。

#### 迁移与兼容影响

- 浏览器状态变更请求必须来自可信来源；管理员危险操作调用方必须按新确认流程提交请求。
- 对象清理调用方应先 dry-run，并通过待回收列表、恢复与到期清理接口管理生命周期。
- 部署需配置可信来源、限流与配额参数；PostgreSQL 初始化会幂等重建不可变审计触发器。

## 0.1.0 — 2026-08-22 — 开发基线

> 发布日期：2026-08-22；发布状态：正式稳定版之前的开发版本

### 新增

- 建立“使用者指南 / 开发者指南 / 更新日志”三个并列正式文档入口。
- 新增面向零基础 GUI 用户的项目、建模、数据、配置、任务、结果和管理手册。
- 新增系统架构、领域追溯、公共契约、扩展、前端、部署、贡献和发布蓝图。
- 新增按三段式版本组织的 Roadmap 与发布门禁。
- 新增可直接手写的设备模型 YAML、设备数据 CSV 和装配 YAML `1.0.0` 目标标准，以及生成器产出的 Solver Bundle 标准。
- 新增计算生成器与求解运行时模块手册，分别说明问题构造、结构化命令、隔离执行和结果适配。

### 变更

- 重构项目 README，以简明列表突出多能模型、边—端物理语义、模块化组合和规划分析等特点，并用“待实现”标记 Roadmap 亮点。
- 将本地 AI 定位为智能化数据准备和一键生成完整规划报告的实现方式，不再作为独立 Roadmap 功能。
- 明确 `backend/pyproject.toml` 是产品版本唯一权威源。
- 正式文档统一围绕 `manual/` 维护，帮助中心直接发布同一份正文。
- `docs/` 只保留 Review 导航；旧规格、合同、路线图、设计输入和开发工作流移入只读归档。
- 架构审查的稳定意图被提炼进开发者指南；与架构宪法冲突的旧定案不再作为开发输入。
- 开发者指南由原则汇总扩展为分模块开发手册；组合根、Core、设备、建模、装配、计算、财务、分析、存储、应用、API、Worker 和持久化均明确作用、输入输出、开发流程、失败语义与完成标准。
- 经 ADR-0003 将目标计算边界调整为 `ValidatedAssemblyArtifact → GeneratorProvider → Solver Bundle → SolverRuntime → ResultAdapter → ComputeResult`；装配文件不包含命令，单位转换由 GeneratorProvider 承担。
- Roadmap 改为只保留尚未实现的工作；完成并验收的事项立即移入 `Unreleased`，不在 Roadmap 保留完成标记或历史副本。
- `0.1.0` 完成后，Roadmap 从下一功能版本 `0.2.0` 开始；合并 AI 能力时不提前后续功能的既定版本号。

### 当前实现说明

- 本次只修改文档和开发蓝图，没有修改设备加载、CSV 导入、装配、计算或 Worker 代码。
- 四种 `1.0.0` 文件契约与 generator/runtime 边界属于生效目标契约；当前目录文件和计算路径尚不能据此宣称兼容，代码迁移按 Roadmap `0.x` 顺序分步进行。

### 修复

- 修正中文使用者指南的失效相对链接。
- 删除或改正超过当前 GUI 能力的说明，包括独立项目版本发布、项目包导入、人工评估和未提供的管理操作。
- 区分产品版本、项目版本、数据版本、配置版本、计算快照和结果证据。

### 移除

- 移除活跃规格、实施计划和历史工作流作为当前权威开发文档的地位；内容仍保存在归档中。

### 已有能力

- 用户登录、首次改密、项目创建与访问控制；
- 图形化系统建模、数据上传与绑定、计算配置和完整校验；
- 方案计算、规划优化、不确定性分析和批量分析任务；
- 结果、四维系统评估、Excel 报告和完整项目包导出；
- 中文和英文界面、简体中文帮助中心；
- Docker 化 API、Worker、前端、数据库、缓存和对象存储运行环境。

### 当前边界

该版本用于建立版本化开发基线。安全 Review、公开契约收敛、历史结果追溯、候选方案应用、项目版本 GUI、导入恢复和全链路验收仍需按 Roadmap 完成，不能视为 `1.0.0` 发布候选。
