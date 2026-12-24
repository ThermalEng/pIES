# 公开契约兼容与数据迁移政策

> 文档状态：生效规范；规范版本：`1.0.0`；上位规范：[架构宪法](ARCHITECTURE_CONSTITUTION.md)（`1.31.0`）

本页是 pIES 自 `2.0.0` 公众正式版起的**唯一权威**版本演进、公开契约冻结、数据升级迁移与第三方制品兼容政策。

## 1. 产品语义化版本约定（`MAJOR.MINOR.PATCH`）

| 版本位 | 触发条件 | 兼容性承诺 |
|---|---|---|
| `MAJOR`（主版本，如 `2.0.0 → 3.0.0`） | 经 ADR 批准的破坏性公共契约变更、核心架构重构或退役既有前置迁移基线 | 允许不兼容变更；须提供明确升级窗口、退役基线清单与迁移指引 |
| `MINOR`（次版本，如 `2.0.0 → 2.1.0`） | 向后兼容的新功能、可选字段、新增公共单位、新内置设备/插件能力 | 保持同主版本公共文件、HTTP API、可编辑草稿、冻结证据与第三方制品兼容 |
| `PATCH`（修订版本，如 `2.0.0 → 2.0.1`） | 缺陷修复、性能优化、文案纠偏与安全加固 | 不引入新的公开必填字段或破坏性行为变化 |

产品版本以安装包元数据（`backend/pyproject.toml` 为主产品唯一事实源，仓内其余子包保持同步对齐）为准，严格区分于文件契约 `schema_version`、第三方求解器软件版本（如 HiGHS `1.16.1`）及设备模型发布修订号（如 `r3`）。

## 2. 公开契约冻结基线（`"1.0.0"`）

`2.0.0` 将 `contracts/schemas/` 目录下的全部 **14 份契约资产（13 份公共 JSON Schema + 1 份平台工程语义数据文件）** 正式冻结于 `schema_version: "1.0.0"` 稳定基线：

- **13 份公共 JSON Schema（`schema_version: "1.0.0"`）**：
  - 设备与数据生成：`ies.device-model`、`ies.data-generator-input`
  - 计算与评价：`ies.calculation-config`、`ies.solver-bundle`、`ies.variable-map`（`variable-map-header-1.0.0.schema.json`）、`ies.primal-solution`、`ies.engineering-solution`、`ies.financial-evaluation`、`ies.evaluation-report`
  - 生态与市场：`ies.algorithm-plugin`、`ies.market-index`、`ies.market-submission`、`ies.publishers`
- **1 份平台工程语义数据文件（`schema_version: "1.0.0"`）**：`ies.platform-semantics`（`platform-semantics-1.0.0.json`）

除上述目录外，其余独立公开文件与归档契约同样冻结于 `"1.0.0"` 基线：

- **CSV 时序数据头（`# schema` / `# schema_version: 1.0.0`）**：`ies.device-data`、`ies.price-series`
- **离线项目包**：`ies.project-package`（清单使用 `format_version: "1.0.0"`）
- **单机运维归档包**：`ies.ops-backup`（清单使用 `schema_version: "1.0.0"`）

### 同主版本（`2.x`）演进规则

- **允许**：新增向后兼容的可选字段、在命名空间化 `extensions` 下承载扩展信息、扩充公共单位词表或新增独立只读响应字段/新端点。
- **禁止**：删除或重命名已冻结必填字段、收紧已有合法值域、改变既有物理单位量纲或财务计算口径、以隐式旧字段别名/响应并集/静默回退掩盖非法输入。
- **主版本升版条件**：仅当经 ADR 批准实施破坏性契约重构时，随产品主版本将受影响契约的 `schema_version` 提升至 `"2.0.0"`；未知或不兼容输入始终按当前 Schema 与业务规则显式报错。

## 3. 数据形态分级兼容与生命周期边界

| 数据形态 | 同主版本升级（`2.x → 2.y`） | `1.x` 试点库升级至 `2.0.0` | 降级与追溯语义 |
|---|---|---|---|
| **PostgreSQL 数据库 Schema** | 自动执行向前幂等版本化迁移 | 保留全部 `1.2.0`–`1.10.0` 迁移脚本，数据库结构可直接升级 | **不支持自动向下迁移**；旧代码误连新库由 `FutureMigrationError` 阻断启动 |
| **可编辑项目草稿、配置与数据集** | 保持向后兼容加载与编辑 | **`1.10.0`–`1.12.0` 试点基线**可平滑保留；**早于 `1.10.0`（`1.7.x`/`1.8.x` 等）**在执行 `1.8.0`/`1.9.0` 迁移时会清理旧财务配置/旧设备目录并将命中旧结构的活动草稿重置为新初始修订，须提前备份并按新契约重建受影响草稿 | 升级前通过 `pies-ops backup` 成套封存，回退使用 `pies-ops rollback`（或配合匹配镜像执行 `restore`） |
| **离线项目包（`*.zip`）** | 同主版本导出的项目包保持可校验导入与 `dataset_id` 重映射 | 符合 `format_version: "1.0.0"` 及现行契约的项目包可直接导入 | 缺必填字段或契约不匹配时在导入边界显式报错，不静默丢弃数据 |
| **不可变历史快照与证据（`CalcSnapshot` / `Evidence` / 导出对象）** | 永久只读保留，跨次版本保持可查阅与可导出 | 原样只读保留，不受旧草稿清理影响 | **不以当前草稿改写历史**；不承诺新版求解器或插件复算得到逐位一致的浮点结果 |

### 向前迁移退役窗口机制

- 数据库结构演进统一经 `backend/iesplan/migrations/` 向前推进，并可在 `GET /api/admin/health` 的 `migrations` 字段只读观测当前已执行与待执行迁移。
- 未来跨主版本确需退役早期过渡迁移脚本时，退役版本号登记至 `RETIRED_MIGRATION_VERSIONS`，并将升级前置基线写入 `REQUIRED_PREREQUISITE_VERSIONS`：
  - 全新空库直接按当前模型建表并登记现行迁移版本，不受退役历史影响；
  - 既有旧库若缺少必需前置版本，启动时立即抛出 `UnsupportedUpgradePathError` 并提示先升级至指定过渡版本后再直升。

## 4. 升级与回滚操作边界

单机 Docker 部署的升级、备份与回退统一通过 `scripts/pies-ops.sh`（Linux/macOS）、`scripts/pies-ops.ps1`（Windows）或预构建镜像模式下的「系统设置 → 系统版本与更新」一键升级入口执行（架构与命令细节见 [部署与运行](deployment.md)）：

1. **升级前强制备份与预拉分离**：命令行 `pies-ops upgrade` 与浏览器一键自动升级共用同一套语义——镜像模式下先不停服预拉目标版本镜像，再暂停写入、生成 `ies.ops-backup@1.0.0` 一致性归档（覆盖 PostgreSQL 逻辑转储、`/data/objects`、`.env` / 部署配置与外层 `.sha256`）并保留当前应用及已就绪插件镜像回滚标签；若目标版本 `fun.maopao.pies.compose-schema` 高于本地编排版本，浏览器拒绝覆写 `docker-compose.yml` 并交由人工按终端指引升级。
2. **回滚与独立恢复的职责区分**：严禁仅回退应用代码/镜像而沿用已迁移的新库，且跨数据库、对象存储与容器镜像的恢复步骤不构成跨子系统整体 ACID 事务：
   - **`pies-ops rollback`**：专用于回退最近一次 `pies-ops upgrade`，会按升级阶段保留的 `pies-rollback-*` 标签回切匹配的应用与插件镜像，随后以单事务恢复数据库并替换 `/data/objects`（默认保留既有部署配置 `.env` 不覆盖）；
   - **`pies-ops restore`**：仅从指定归档恢复数据库（单事务还原）、`/data/objects` 与可选配置（显式传入 `--restore-env` / `-RestoreEnv` 时覆盖），**不会自动回切应用或插件镜像**（若当前宿主机缺少对应插件镜像仅输出告警）；跨版本单独执行 `restore` 时，运维人员须先自行切回匹配版本的应用与插件镜像。
3. **官方内置套件增量收敛**：主程序升级冷启动时，系统按声明的 `(version/revision, compatibility.pies)` 自动安装新增官方制品并刷新变动的活跃内置制品，同时严格遵守三条底线：
   - **绝不复活**管理员已显式禁用的官方制品；
   - **绝不覆盖**管理员通过本地上传或在线市场替换的非内置制品；
   - **逐用户保留**各成员既有的设备与插件启用偏好。

## 5. 第三方设备原型与算法插件兼容性规则

- **兼容声明写法**：所有算法插件（`plugin.yaml` / `meta.yaml`）以及提交至公共市场或携带 `meta.yaml` 的设备原型包，必须显式声明 `compatibility.pies`（推荐 `>=2.0.0,<3.0.0`；若明确兼容历史 `1.x` 契约，可保留真实下界并放宽上限至 `<3.0.0`，如 `>=1.12.0,<3.0.0`）。仅本地离线上传的 `.device.zip` 允许按[设备模型 YAML 与设备原型包](formats/device-model-yaml.md)省略 `meta.yaml`。
- **边界拒绝与存量告警区分**：
  - **导入/安装/提交闸门拒绝**：离线导入（含 `meta.yaml` 或插件包）、在线市场安装以及任务提交/数据生成闸门均强制校验 `compatibility.pies`，不满足当前平台版本时立即以 `ECO-COMPAT-001` 拒绝；被拒绝的上传不会入库，也不会出现在健康检查页。
  - **升级后存量告警**：`GET /api/admin/health` 的 `official_suite.incompatible_artifacts` 仅汇总**已安装且处于 `ready` 状态但不再兼容当前平台版本的存量制品**（典型如平台跨主版本升级后残留的旧制品）。
- **插件版本与契约版本解耦**：插件自身语义版本（如 `ies.solver.highs@1.16.1`）与设备原型修订号（`r3`）独立演进，仅在接口输入/输出契约变化时才调整 `consumes` / `produces` 中的契约版本标识。
