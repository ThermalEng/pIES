# 公开契约兼容与数据迁移政策

> 文档状态：生效规范；规范版本：`1.0.0`；上位规范：[架构宪法](ARCHITECTURE_CONSTITUTION.md)（`1.30.0`）

本页是 pIES 自 `2.0.0` 公众正式版起的**唯一权威**版本演进、公开契约冻结、数据升级迁移与第三方制品兼容政策。

## 1. 产品语义化版本约定（`MAJOR.MINOR.PATCH`）

| 版本位 | 触发条件 | 兼容性承诺 |
|---|---|---|
| `MAJOR`（主版本，如 `2.0.0 → 3.0.0`） | 经 ADR 批准的破坏性公共契约变更、核心架构重构或退役既有前置迁移基线 | 允许不兼容变更；须提供明确升级窗口、退役基线清单与迁移指引 |
| `MINOR`（次版本，如 `2.0.0 → 2.1.0`） | 向后兼容的新功能、可选字段、新增公共单位、新内置设备/插件能力 | 保持同主版本公共文件、HTTP API、可编辑草稿、冻结证据与第三方制品兼容 |
| `PATCH`（修订版本，如 `2.0.0 → 2.0.1`） | 缺陷修复、性能优化、文案纠偏与安全加固 | 不引入新的公开必填字段或破坏性行为变化 |

产品版本以安装包元数据（`backend/pyproject.toml` 为主产品唯一事实源，仓内其余子包保持同步对齐）为准，严格区分于文件契约 `schema_version`、第三方求解器软件版本（如 HiGHS `1.16.1`）及设备模型发布修订号（如 `r3`）。

## 2. 公开契约冻结基线（`schema_version: "1.0.0"`）

`2.0.0` 将 `contracts/schemas/` 下全部 **14 份公共契约**正式冻结于 `"1.0.0"` 稳定基线：

- 设备与数据：`ies.device-model`、`ies.device-data`、`ies.price-series`、`ies.data-generator-input`
- 计算与评价：`ies.calculation-config`、`ies.solver-bundle`、`ies.variable-map-header`、`ies.primal-solution`、`ies.engineering-solution`、`ies.financial-evaluation`、`ies.evaluation-report`
- 平台与生态：`ies.algorithm-plugin`、`ies.market-index`、`ies.market-submission`、`ies.publishers`、`ies.platform-semantics`（及项目包 `ies.project-package`、运维归档 `ies.ops-backup`）

### 同主版本（`2.x`）演进规则

- **允许**：新增向后兼容的可选字段、在命名空间化 `extensions` 下承载扩展信息、扩充公共单位词表或新增独立只读响应字段/新端点。
- **禁止**：删除或重命名已冻结必填字段、收紧已有合法值域、改变既有物理单位量纲或财务计算口径、以隐式旧字段别名/响应并集/静默回退掩盖非法输入。
- **主版本升版条件**：仅当经 ADR 批准实施破坏性契约重构时，随产品主版本将受影响契约的 `schema_version` 提升至 `"2.0.0"`；未知或不兼容输入始终按当前 Schema 与业务规则显式报错。

## 3. 数据形态分级兼容与生命周期边界

| 数据形态 | 同主版本升级（`2.x → 2.y`） | `1.x` 试点库升级至 `2.0.0` | 降级与追溯语义 |
|---|---|---|---|
| **PostgreSQL 数据库 Schema** | 自动执行向前幂等版本化迁移 | 保留全部 `1.2.0`–`1.10.0` 迁移脚本，支持备份后平滑直升 | **不支持自动向下迁移**；旧代码误连新库由 `FutureMigrationError` 阻断启动 |
| **可编辑项目草稿、配置与数据集** | 保持向后兼容加载与编辑 | 经启动期迁移后保持可用 | 升级前通过 `pies-ops backup` 成套封存，回退使用 `pies-ops rollback` / `restore` |
| **离线项目包（`*.zip`）** | 同主版本导出的项目包保持可校验导入与 `dataset_id` 重映射 | 符合 `1.0.0` 公开契约的项目包可直接导入 | 缺必填字段或契约不匹配时在导入边界显式报错，不静默丢弃数据 |
| **不可变历史快照与证据（`CalcSnapshot` / `Evidence` / 导出对象）** | 永久只读保留，跨次版本保持可查阅与可导出 | 原样保留可追溯 | **不以当前草稿改写历史**；不承诺新版求解器或插件复算得到逐位一致的浮点结果 |

### 向前迁移退役窗口机制

- 数据库结构演进统一经 `backend/iesplan/migrations/` 向前推进，并可在 `GET /api/admin/health` 的 `migrations` 字段只读观测当前已执行与待执行迁移。
- 未来跨主版本确需退役早期过渡迁移脚本时，退役版本号登记至 `RETIRED_MIGRATION_VERSIONS`，并将升级前置基线写入 `REQUIRED_PREREQUISITE_VERSIONS`：
  - 全新空库直接按当前模型建表并登记现行迁移版本，不受退役历史影响；
  - 既有旧库若缺少必需前置版本，启动时立即抛出 `UnsupportedUpgradePathError` 并提示先升级至指定过渡版本后再直升。

## 4. 升级与回滚操作边界

单机 Docker 部署的升级、备份与回退统一通过 `scripts/pies-ops.sh`（Linux/macOS）或 `scripts/pies-ops.ps1`（Windows）执行（命令细节见 [部署与运行](deployment.md)）：

1. **升级前强制备份**：`pies-ops upgrade` 自动暂停写入、生成 `ies.ops-backup@1.0.0` 一致性归档（覆盖 PostgreSQL 逻辑转储、`/data/objects`、`.env` / 部署配置与外层 `.sha256`）并保留当前应用及已就绪插件镜像回滚标签。
2. **失败或人工回退**：严禁仅回退应用代码/镜像而沿用已迁移的新库；必须使用 `pies-ops rollback`（或 `restore`）原子恢复匹配的数据库、对象存储与插件镜像。
3. **官方内置套件增量收敛**：主程序升级冷启动时，系统按声明的 `(version/revision, compatibility.pies)` 自动安装新增官方制品并刷新变动的活跃内置制品，同时严格遵守三条底线：
   - **绝不复活**管理员已显式禁用的官方制品；
   - **绝不覆盖**管理员通过本地上传或在线市场替换的非内置制品；
   - **逐用户保留**各成员既有的设备与插件启用偏好。

## 5. 第三方设备原型与算法插件兼容性规则

- **兼容声明写法**：设备原型（`meta.yaml`）与算法插件（`meta.yaml` / `plugin.yaml`）必须显式声明 `compatibility.pies`（推荐 `>=2.0.0,<3.0.0`；若明确兼容历史 `1.x` 契约，可保留真实下界并放宽上限至 `<3.0.0`，如 `>=1.12.0,<3.0.0`）。
- **边界强制校验**：平台在离线导入、在线市场安装、官方套件同步检查及任务提交/数据生成闸门统一执行 SemVer 区间校验；不满足当前平台版本时以 `ECO-COMPAT-001` 明确拒绝，并在 `/api/admin/health` 的 `official_suite.incompatible_artifacts` 中暴露告警。
- **插件版本与契约版本解耦**：插件自身语义版本（如 `ies.solver.highs@1.16.1`）与设备原型修订号（`r3`）独立演进，仅在接口输入/输出契约变化时才调整 `consumes` / `produces` 中的契约版本标识。
