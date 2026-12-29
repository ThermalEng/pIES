# 公开契约兼容与数据迁移政策

> 文档状态：生效规范；规范版本：`1.0.0`；上位规范：架构宪法（`1.34.0`）

本页是 pIES 自 `2.0.0` 公众正式版起的**唯一权威**版本演进、公开契约冻结、数据升级迁移与第三方制品兼容政策。

## 1. 产品语义化版本约定（`MAJOR.MINOR.PATCH`）

| 版本位 | 触发条件 | 兼容性承诺 |
|---|---|---|
| `MAJOR`（主版本，如 `2.0.0 → 3.0.0`） | 经 ADR 批准的破坏性公共契约变更、核心架构重构或退役既有前置迁移基线 | 允许不兼容变更；须提供明确升级窗口、退役基线清单与迁移指引 |
| `MINOR`（次版本，如 `2.0.0 → 2.1.0`） | 向后兼容的新功能、可选字段、新增公共单位、新内置设备/插件能力 | 保持同主版本公共文件、HTTP API、可编辑草稿、冻结证据与第三方制品兼容 |
| `PATCH`（修订版本，如 `2.0.0 → 2.0.1`） | 缺陷修复、性能优化、文案纠偏与安全加固 | 不引入新的公开必填字段或破坏性行为变化 |

产品版本以安装包元数据（`backend/pyproject.toml` 为主产品唯一事实源，仓内其余子包保持同步对齐）为准，严格区分于文件契约 `schema_version`、第三方求解器软件版本（如 HiGHS `1.16.1`）及设备模型发布修订号（如 `r3`）。

## 2. 公开契约冻结基线（`"1.0.0"`）

`2.0.0` 将 `contracts/schemas/` 目录下的公开契约资产正式冻结于 `schema_version: "1.0.0"` 稳定基线；`2.2.0` 在同主版本内新增可选模型结构提示契约 `ies.model-structure@1.0.0`，当前共计 **15 份契约资产（14 份公共 JSON Schema + 1 份平台工程语义数据文件）**：

- **14 份公共 JSON Schema（`schema_version: "1.0.0"`）**：
  - 设备与数据生成：`ies.device-model`、`ies.data-generator-input`
  - 计算与评价：`ies.calculation-config`、`ies.solver-bundle`、`ies.model-structure`（`model-structure-1.0.0.schema.json`，可选求解器无关模型结构信息）、`ies.variable-map`（`variable-map-header-1.0.0.schema.json`）、`ies.primal-solution`、`ies.engineering-solution`、`ies.financial-evaluation`、`ies.evaluation-report`
  - 生态与市场：`ies.algorithm-plugin`、`ies.market-index`、`ies.market-submission`、`ies.publishers`
- **1 份平台工程语义数据文件（`schema_version: "1.0.0"`）**：`ies.platform-semantics`（`platform-semantics-1.0.0.json`）

除上述目录外，其余独立公开文件与归档契约同样冻结于 `"1.0.0"` 基线：

- **CSV 时序数据头（`# schema` / `# schema_version: 1.0.0`）**：`ies.device-data`（统一承载设备运行数据与时变价格列）
- **离线项目包**：`ies.project-package`（清单使用 `format_version: "1.0.0"`）
- **单机运维归档包**：`ies.ops-backup`（清单使用 `schema_version: "1.0.0"`）

### 同主版本（`2.x`）演进规则

- **允许**：新增向后兼容的可选字段、在命名空间化 `extensions` 下承载扩展信息、扩充公共单位词表或新增独立只读响应字段/新端点。
- **禁止**：删除或重命名已冻结必填字段、收紧已有合法值域、改变既有物理单位量纲或财务计算口径、以隐式旧字段别名/响应并集/静默回退掩盖非法输入。
- **主版本升版条件**：仅当经 ADR 批准实施破坏性契约重构时，随产品主版本将受影响契约的 `schema_version` 提升至 `"2.0.0"`；未知或不兼容输入始终按当前 Schema 与业务规则显式报错。

### 经批准的 `2.x` 原地收口例外（`ADR-0024`）

参照 `68e98d8a` 提前退役 `monthly_daily` 的先例，在 `2.0.0` 早期窗口经 `ADR-0024` 统一批准对 4 组历史遗留公开契约字段/模式在 `"1.0.0"` 基线内原地收口，避免长期保留双轨垫片：

1. **4 份冻结 Schema 废弃字段清理**：`ies.financial-evaluation` 移除 `tax_cash.income[].tax`（统一使用 `.assessed`）；`ies.platform-semantics` 与规划约束白名单将旧 5 类标量约束标签（`load_balance` / `capacity_limit` / `co2_limit` / `annual_purchase_cost_limit` / `ratio`）收口为 `scalar_relation`（与 `step_relation`、`amount_relation` 对齐）；`ies.algorithm-plugin` 移除 `advanced`（`streaming_bundle` / `binary`）与 `tests[].input`（统一使用 `tests[].in`）；`ies.market-index` 移除 `compatibility.sdk`。
2. **禁用 `data_repeat`（B2）**：生成器、设备模型、CSV 头与装配契约全面禁止 `data_repeat`；迁移脚本为存量手工上传的 `data_repeat` 数据集追加 `data_raw` 新版本（保留历史版本不可变），并为可解析的活动草稿 `data_repeat` 绑定（含短周期旧价格序列）自动创建并物化 `ies.data_generator.naive@2.0.0`（`data_full`）后重绑，仅在来源无法解析时安全回退为解绑。
3. **合并 `ies.price-series` 与替换 `pricing.ref`（B3）**：保留 `constant` 固定单价与阶梯电价；仅对 `time_series` 计价将 `ies.price-series` 合并进 `ies.device-data`，`pricing.ref` 替换为 `pricing.dataset_version_id`（并支持可选 `column`），并由迁移脚本自动将库内旧价格数据集与活动草稿的 `price_object_id` 迁移为项目 `ies.device-data` 数据集版本。
4. **移除设备原型旧单块 `economics` 与自带示例 CSV（B9）**：设备原型 Schema 与解析器仅保留 `regional_economics` 与 `constant` 预定义默认，禁止 `.device.zip` 携带 `data/*.csv`；库内旧原型由迁移脚本按地区/币种自动包装迁移（无有效地区且无币种时不伪造地区并明确报告），全部 16 个官方设备统一升版至 `r4`。

**统一迁移边界（整库升级与老项目包导入共用同一套版本段迁移链）**：公开版本段迁移（当前开发滚动段 `next_release`）同时服务于两个入口——① PostgreSQL 存量库启动升级；② 导入旧版离线项目包（`.pies.zip`，其清单携带 `exporter_version` 且满足 `MIN_UPGRADE_FROM <= exporter_version <= 当前版本`）时，在 `confirm_import` 同一数据库事务内先落库恢复原内容，再直接复用同一套公开版本段迁移并执行迁移后严格校验（失败整体回滚），无需在业务层维护第二套离线兼容代码；历史不可变快照、项目版本与结果证据依然保持只读。低于 `MIN_UPGRADE_FROM` 或高于当前版本的项目包在导入提案边界显式拒收；库外单文件（旧本地 CSV、旧 `.device.yaml`）不在运行期兼容范围内。

## 3. 数据形态分级兼容与生命周期边界

| 数据形态 | 公开版本间升级（`2.0.0 → 后续公开版`） | 降级与追溯语义 |
|---|---|---|
| **PostgreSQL 数据库 Schema** | 按公开版本段向前幂等链式迁移（跨多版升级自动按序执行全部中间版本段）；全新空库直接建最新表并登记当前基线水位 | **不支持自动向下迁移**；旧代码误连新库由 `FutureMigrationError` 阻断启动；低于 `MIN_UPGRADE_FROM`（当前 `2.0.0`，未公开的 `1.x` 过渡脚本已整体退役）的既有老库由 `UnsupportedUpgradePathError` 阻断 |
| **可编辑项目草稿、配置与数据集** | 保持向后兼容加载与编辑；如遇公开契约退役特性，在迁移段边界显式转换或标记待重绑并输出迁移报告，不在业务代码保留运行期兼容垫片 | 升级前通过 `pies-ops backup` 成套封存，回退使用 `pies-ops rollback`（或配合匹配镜像执行 `restore`） |
| **离线项目包（`*.zip`）** | 导出版本满足 `MIN_UPGRADE_FROM <= exporter_version <= 当前版本` 的项目包在确认导入同一事务内先落库恢复原内容，再自动复用公开版本段向前链式迁移、同步有效财务快照并严格校验（失败整体回滚），随后执行插件实例升级 | 低于 `MIN_UPGRADE_FROM` 或高于当前版本的项目包在导入提案边界直接拒收；缺必填字段或迁移后契约不匹配时显式报错，不静默丢弃数据 |
| **不可变历史快照与证据（`CalcSnapshot` / `Evidence` / `ProjectVersion` / 导出对象）** | 永久只读保留，迁移脚本严禁改写历史快照与证据内容 | **不以当前草稿改写历史**；不承诺新版求解器或插件复算得到逐位一致的浮点结果 |

### 按公开版本段组织的向前迁移机制（方案 A）

- **首个公开基线与单源前置声明**：`2.0.0` 为首个公开正式版基线，未公开的 `1.x` 历史迁移脚本已整体退役（其遗留版本号登记于 `RETIRED_MIGRATION_VERSIONS`，真实 `v2.0.0` 生产库凭借末条哨兵记录自动满足 `2.0.0` 基线前置校验）。`MIN_UPGRADE_FROM` 与版本段链集中收口在 `iesplan.migrations` 注册表，为 Python 护栏的唯一事实源，并可通过 `python -m iesplan.migrations --print-min-upgrade-from` 输出供构建与升级流程读取。
- **开发期滚动累加、发版前汇总冻结**：开发期间，凡涉及数据库结构、约束或需要转换既有持久化 JSON/YAML 数据的契约变更，均须将幂等迁移步骤登记至版本无关的待发布滚动段（`next_release`），不提前耦合下一公开版本号；仅包含严格向后兼容的可选新增字段（带安全默认值）或新增带版本号模板/插件 ID、无需改写数据库或存量草稿数据的变更，豁免登记空操作步骤（旧模板与历史快照保持原样）。发版打 Tag 前经汇总确认将滚动段冻结为不可变的公开版本段文件并重置滚动段为空（`python -m iesplan.migrations --verify-release-ready` 门禁校验）。
- **跨多版链式升级约束**：所有迁移段必须使用原生 SQL 与纯 JSON 变换，**严禁导入会随未来版本演进的业务 ORM 模型**，确保跨多版连续执行每一公开版本段安全无漂移；可通过 `python -m iesplan.migrations --precheck` 在升级动库前只读校验护栏、在途任务排空及受影响草稿清单，并通过 `GET /api/admin/health` 的 `migrations` 字段只读观测状态。

## 4. 升级与回滚操作边界

单机 Docker 部署的升级、备份与回退统一通过 `scripts/pies-ops.sh`（Linux/macOS）、`scripts/pies-ops.ps1`（Windows）或预构建镜像模式下的「系统设置 → 系统版本与更新」一键升级入口执行（架构与命令细节见 [部署与运行](deployment.md)）：

1. **升级前强制备份与预拉分离**：命令行 `pies-ops upgrade` 与浏览器一键自动升级共用同一套语义——镜像模式下先不停服预拉目标版本镜像，再暂停写入、生成 `ies.ops-backup@1.0.0` 一致性归档（覆盖 PostgreSQL 逻辑转储、`/data/objects`、`.env` / 部署配置与外层 `.sha256`）并保留当前应用及已就绪插件镜像回滚标签；若目标版本 `fun.maopao.pies.compose-schema` 高于本地编排版本，浏览器拒绝覆写 `docker-compose.yml` 并交由人工按终端指引升级。
2. **回滚与独立恢复的职责区分**：严禁仅回退应用代码/镜像而沿用已迁移的新库，且跨数据库、对象存储与容器镜像的恢复步骤不构成跨子系统整体 ACID 事务：
   - **`pies-ops rollback`**：专用于回退最近一次 `pies-ops upgrade`，会按升级阶段保留的 `pies-rollback-*` 标签回切匹配的应用与插件镜像，随后以单事务恢复数据库并替换 `/data/objects`（默认保留既有部署配置 `.env` 不覆盖）；
   - **`pies-ops restore`**：仅从指定归档恢复数据库（单事务还原）、`/data/objects` 与可选配置（显式传入 `--restore-env` / `-RestoreEnv` 时覆盖），**不会自动回切应用或插件镜像**（若当前宿主机缺少对应插件镜像仅输出告警）；跨版本单独执行 `restore` 时，运维人员须先自行切回匹配版本的应用与插件镜像。
3. **官方内置套件增量收敛与全库官方实例升级**：主程序升级冷启动时，系统按声明的 `(version/revision, compatibility.pies)` 先完成新增官方制品安装与变动官方制品的升级收敛，随后自动扫描库中**全部未删除项目（含活跃 `active` 与归档 `archived`）**的可编辑配置（最新 `CalculationConfig` 与未废弃 `datasets.generator_recipe`），将引用已升级官方插件的实例统一迁移至新版本（绝不改写不可变历史快照/证据），同时严格遵守三条底线：
   - **绝不复活**管理员已显式禁用的官方制品；
   - **绝不覆盖**管理员通过本地上传或在线市场替换的非内置制品；
   - **逐用户保留**各成员既有的设备与插件启用偏好。

## 5. 第三方设备原型与算法插件兼容性规则

平台将兼容性严格拆分为**两层解耦边界**——**主程序 ↔ 插件（子契约握手）**与**插件 ↔ 项目实例（实例迁移）**：

### 5.1 主程序 ↔ 插件（按子契约独立演进）

- **三项联合判定**：任意算法插件与当前主程序兼容，必须同时满足：① `compatibility.pies`（宿主容器运行底座范围，推荐 `>=2.0.0,<3.0.0`）命中当前主程序版本；② `plugin.yaml` 的 `schema_version` 属于平台受支持清单版本；③ 插件声明的每条 `consumes` / `produces` 子接口契约版本均位于平台受支持子契约表内。仅本地离线上传的 `.device.zip` 允许按[设备模型 YAML 与设备原型包](formats/device-model-yaml.md)省略 `meta.yaml`。
- **按子契约独立升版与有界薄 wrapper**：每类插件只声明自己直接对话的 1–2 份子契约（如求解器仅依赖 `ies.solver-bundle.mps` → `ies.primal-solution`，财务评价器仅依赖 `ies.engineering-solution` → `ies.financial-evaluation`）。当某份子契约发生破坏性升级时，仅升级该子契约主版本，避免误杀无关插件；平台过渡期内最多保留「当前版 + 1 个紧邻旧主版」的薄转换层（wrapper），不维护多代链式垫片。
- **边界拒绝与存量告警区分**：
  - **导入/安装/提交闸门拒绝**：离线导入（含 `meta.yaml` 或插件包）、在线市场安装以及任务提交/数据生成闸门均强制校验上述三项兼容条件，不满足时立即以 `ECO-COMPAT-001` 拒绝；被拒绝的上传不会入库，也不会出现在健康检查页。
  - **升级后存量告警**：`GET /api/admin/health` 的 `official_suite` 返回 `{in_sync, synced_pies_version, last_synced_at, disabled_official_ids, incompatible_artifacts}`，其中 `incompatible_artifacts[]` 汇总**已安装且处于 `ready` 状态但不再兼容当前平台版本或子契约表的存量制品**，每项含 `{id, kind, version, required_pies, actual_pies, reason?, unsupported_contracts?}`（镜像元数据通过 OCI 标签 `fun.maopao.pies.min-upgrade-from` 透出最低前置版本 `min_upgrade_from`）。
  - **市场索引兼容性键**：`meta.yaml` / `index.json` 的 `compatibility` 仅包含必填 `pies` 约束（`additionalProperties: false`）；子接口契约版本统一声明于 `plugin.yaml` 的 `consumes` / `produces`。

### 5.2 插件 ↔ 项目实例（三入口实例升级机制）

- **声明与隔离边界**：插件自身语义版本（如 `ies.solver.highs@1.16.2`）独立演进。实例版本低于已安装插件版本时，若现有实例参数直接通过新版 `parameters_schema` 与绑定校验，可自动升级；若参数结构存在破坏性变更，插件可在 `plugin.yaml` 中可选声明 `migration: {entrypoint, from_versions}`，由平台经 `job_runner` 在**插件自己的隔离 Docker 容器**内以纯 JSON-in/JSON-out 执行（严禁热加载进 API/Worker 宿主进程）。无满足条件的迁移脚本、脚本失败或本地插件版本低于实例版本时均判为不兼容。
- **三入口协同闭环**：
  1. **官方升级**：`bootstrap_official_suite` 先完成官方插件升版，再对库中全部未删除项目（`active` + `archived`）自动升级受影响的官方插件实例；
  2. **进入项目**：点击进入项目时调用 `GET /api/projects/{id}/plugin-compatibility` 比对项目全部实例——兼容则静默进入；不兼容但允许升级则弹窗询问是否升级（经 `POST /api/projects/{id}/plugin-compatibility/upgrade` 执行）；无升级脚本或不满足则明确弹窗告知不兼容原因；
  3. **导入项目**：确认导入项目包时检查新项目全部实例——官方插件实例直接自动升级，非官方插件实例按入口 2 标准逐个弹窗确认或告知不兼容。
