# 部署与运行

> 文档状态：生效蓝图；规范版本：`1.2.0`；上位规范：[架构宪法](ARCHITECTURE_CONSTITUTION.md)

## 运行环境边界

pIES 的构建、测试、格式化、数据库迁移验证及浏览器端到端验收统一在 Docker 容器内完成，宿主机不安装应用运行依赖，仅保留 Docker 引擎、代码仓库与受控数据目录。

## 统一部署配置

控制面服务及临时容器执行策略共用同一份 TOML 部署配置文件（默认位于 `backend/deploy/pies.toml`，镜像内路径 `/app/deploy/pies.toml`），由组合根在启动时解析为不可变类型化配置：

- **配置覆盖优先级**：代码显式传入 ＞ 环境变量 `PIES_DEPLOY_CONFIG_FILE` 指向的挂载文件 ＞ 包内默认文件；应用运行参数不接受零散环境变量覆盖，避免配置多头维护。
- **默认值唯一源**：任务并发槽位、超时上限、求解与容器资源策略及新建表单默认初值（前端通过 `GET /api/deployment/defaults` 读取）仅在此文件维护。
- **敏感信息与编排参数**：数据库凭证、`PIES_SECRET_KEY` 等密钥与容器端口、网络编排仍由环境变量或部署平台注入，禁止提交到仓库默认配置。

## Docker Compose 部署架构（`1.2.0`）

在仓库根目录执行启动命令（源码或 `Dockerfile` 变更后须加 `--build` 重新构建受影响服务）：

```bash
docker compose up -d --build
```

默认 Web 入口为 `http://localhost:8080`。常驻服务精简收敛为五个核心容器：

- `web`：静态前端站点及帮助中心（`nginx`）；
- `backend`：统一控制面进程——承担同步 HTTP API、权限与事务、编辑态快速校验、IO 编排及异步计算资源调度（内部划分 HTTP 请求线程与长时调度/大文件 IO/镜像构建线程，确保请求线程不卡死）；
- `job_runner`：容器编排代理服务——仅暴露五个固定业务操作契约（`build_plugin`、`start_stage`、`inspect_stage`、`stop_stage`、`cleanup_stage`），负责按统一契约构建插件镜像及拉起/回收临时断网计算容器；
- `postgres`：权威关系数据库（任务队列、快照、进度与结果索引均以关系数据库为权威源；`redis` 非任务调度必需依赖）。

**任务并发配置**：实际计算并发由部署配置 `[worker]` 中的槽位上限与宿主机容器资源共同控制；各计算步骤均以独立临时断网容器运行，在状态与有效产物持久化后清理容器与临时文件，不再部署独立的常驻 `compute_worker` 与 `io_worker` 守护进程；`evaluators[]` 在有可行解后并联运行且相互故障隔离。

**空库启动注意**：首次初始化空数据库时，应由单 `backend` 控制面实例完成建表、迁移与内置身份播种；如初始化失败，先排查日志与库状态。

### 移动或重命名仓库目录

`docker-compose.yml` 已固定项目名称为 `pies`，迁移仓库目录前建议先停止现有容器再在新路径重建：

```bash
docker compose down
# 移动或改名目录后在新目录执行
docker compose up -d --build
```

`./data` 目录下的持久化数据随仓库整体移动保留。若存在早期的遗留 Compose 项目名，先通过 `docker compose ls -a` 确认，再执行 `docker compose -p <旧项目名> down --remove-orphans` 清理旧容器引用。

## 开发者日常验证流程

1. 按变更范围构建并启动测试容器，遵循[前端验收分工](frontend.md#浏览器探索与自动回归)选择验证内容：
   - **纯文档改动**：构建前端帮助中心并校验目录链接、Markdown 解析与示例测试；
   - **后端改动**：在 Docker 中运行受影响模块、Application/API/调度与容器执行测试，涉及持久化或迁移时使用真实 PostgreSQL 验证；
   - **前端或交互改动**：运行逻辑单测并在隔离 Docker 栈执行 Playwright 真实浏览器回归（测试环境使用独立 Compose 项目与数据卷，不混用开发数据）。
2. 测试完成后及时清理临时测试容器与测试生成的镜像（保留基础镜像），释放磁盘空间。

## 临时计算容器隔离与资源观测

- **按文件交接与不可变节点划分容器**：只在需要计算隔离、资源控制或第三方可替换的计算环节（`data_generator`、`generator`、`solver`、`evaluator` 及一体化 `algorithm`）建立临时容器边界；设备方程解析、单位换算、装配校验与纯函数库保持为可复用 Python 库，不盲目拆成容器间调用。
- **全步骤断网容器隔离**：计算环节由 `backend` 经 `job_runner` 固定业务接口拉起独立一次性容器执行：默认 `--network=none` 与独立 CPU/内存限额，无数据库/对象存储凭证与宿主机代码目录权限；仅按步骤只读挂载 `/work/in` 冻结输入与可写挂载 `/work/out` 声明输出，容器生命周期严格遵循统一顺序：

```text
启动容器 → 独立执行 → 自然退出 / 取消 / 超时 → 收集退出状态与声明输出 → 持久化有效产物 → 清理容器与临时文件
```
- **构建与运行分离及三阶段网络隔离**：插件基础镜像（`pies-plugin-base:latest`）与声明了 `requirements.txt` 的插件在受控构建阶段允许拉取依赖（且后者仅使用单一 `--index-url`）；无额外依赖的插件镜像构建强制 `--network=none`；`job_runner` 的 `build_plugin` 流程在独立执行单元中基于官方基础镜像生成插件计算镜像（避免阻塞 HTTP 请求与计算调度，超时采用简单执行单元终止机制，不深入 Docker SDK 私有对象、底层 socket 或响应流内部），全部插件自检与任务运行期均强制 `--network=none`，严禁联网或动态下载依赖；计算可追溯性依靠冻结生成的不可变输入文件、快照与持久化产物保障，不强行要求一次即毁的容器运行环境不可变，清理失败仅记告警而不污染业务结论。
- **固定业务级容器接口**：`backend` 与所有临时计算容器均不直接挂载宿主机 `/var/run/docker.sock`，容器编排统一收口于 `job_runner` 固定五个业务操作契约，不透传通用 Docker 参数或任意宿主机路径。
- **资源限额与 OOM 状态观测**：系统不设定统一的固定内存上限，部署者依据宿主承载力配置容器限额与部署策略。通过容器元数据读取 CPU/内存限额与 `State.OOMKilled` 状态并在任务详情展示；无法读取时记为未知，不阻断运行。确认发生 OOM 或 `MemoryError` 时任务按资源耗尽失败并释放槽位，不自动在相同资源下重试或擅自修改模型/精度掩盖问题。

## 生产安全基线

生产环境上线前必须核对：

1. 设置高强度且唯一的 `PIES_SECRET_KEY`；
2. 注入随机初始管理员密码并在首次登录后修改；
3. 替换默认数据库凭证，禁止开发默认密码进入生产；
4. 在可信反向代理层启用 HTTPS，并限制数据库、Redis、对象存储、`job_runner` 及管理端口的外部访问；
5. 制定数据目录、卷容量、备份周期与恢复演练责任机制。

## 开发阶段数据库与架构更新策略

项目正式发布前，架构精简（如移除独立 `task_leases` 租约表与启动期数据库触发器）不建设两套数据模型并存或旧库自动改造兼容层：

1. **开发库直接按当前 Schema 重建**：变更表结构后建议先 `docker compose down` 清理旧开发环境卷/库目录，再由单 `backend` 控制面实例冷启动完成建表、迁移与内置身份播种。
2. **一键构建插件基础镜像并拉起容器栈**：在仓库根目录直接执行 `docker compose up -d --build`，一次性 `plugin_base` 服务会自动基于 `docker/Dockerfile.plugin-base` 构建通用运行时基础镜像 `pies-plugin-base:latest`（预装 `numpy`、`highspy==1.16.1`、`highspy-extras==1.16.1` 与 `pyyaml`，零 pIES 私有 SDK 或 `iesplan` 领域代码，无预设 runner `ENTRYPOINT`），`backend` 镜像内附构建期离线打包的官方基础套件 `/app/official-suite/`（由 `PIES_OFFICIAL_SUITE_DIR` 指向），首次冷启动通过标准导入流程安装官方基础设备原型，并经标准构建与断网自检流程安装官方基础数据生成器与核心求解、评价插件。

   从只初始化过四个官方插件的版本升级时，现有成员会在首次启动后获得 11 种基础设备，并保留各自的插件启用状态。
3. **可选独立公共市场与无状态投稿网关**：若需联网生态或自建团队市场，可单独部署静态市场目录（`market/`）及独立无状态投稿网关（`market_gateway/`）；随后由管理员在 `/admin/ecosystem` 切换 `market_mode = "online"`。
4. **单当前生效版本升级策略**：按 `(kind, stable_id)` 仅保留 **1 个当前生效版本**，升级或停用下架直接替换生效条目并尽最大努力清理旧镜像；平台不保证制品变更后尚未执行相关计算阶段的在途任务能够继续完成。

## 健康检查、备份、升级与回滚

- **健康与就绪分离**：`healthz` 仅反映进程存活；`readyz` 聚合检查数据库、存储与 `job_runner` 代理连通性；管理员运维接口 `GET /api/admin/health` 同步暴露数据库迁移状态（`migrations`）与官方内置套件同步/兼容状态（`official_suite`，含已禁用官方制品与不兼容旧制品告警）。故障排查按 `容器状态 → healthz → readyz 失败项 → /api/admin/health → 模块日志（关联 request/task/attempt ID）` 逐级定位。
- **单机一键一致性运维工具（`scripts/pies-ops.sh` / `scripts/pies-ops.ps1`）**：
  - 遵循零宿主机运行依赖约定（仅依赖 Docker / Docker Compose v2 与系统内置 `tar`），Linux/macOS（兼容 macOS 默认 Bash 3.2）与 Windows（PowerShell 5.1/7+）双端生成 **100% 跨平台互通的 `ies.ops-backup@1.0.0`** 归档包（含 `manifest.json` 契约清单、PostgreSQL `pg_dump -Fc` 逻辑快照 `db.dump`、受管对象目录 `objects.tar.gz` 及 `.env` / 可选 `--deploy-config` 指定的宿主机自定义 `pies.toml`，外层附伴生 `.sha256` 校验文件，自动排除 `./data/stages` 与 `./data/redis` 可重建缓存）。
  - **Linux / macOS（Bash）常用命令**：

```bash
# 1. 一致性备份（短停 web+backend 冻结写入面，完成后自动拉起并校验 /api/readyz）
bash scripts/pies-ops.sh backup --keep 7

# 2. 只读完整性校验（外部 .sha256 + manifest.json + objects.tar.gz + pg_restore --list）
bash scripts/pies-ops.sh verify backups/pies-backup-<timestamp>-<version>.tar.gz

# 3. 一致性恢复（空目录自动先还原 .env → 自动生成 pre-restore 兜底快照 → 单事务清库并还原 DB → 原子替换 /data/objects）
bash scripts/pies-ops.sh restore backups/pies-backup-<timestamp>-<version>.tar.gz

# 4. 升级到指定版本或 master 最新版（自动停写备份 + 保留应用与已就绪插件旧镜像 pies-rollback-* + 重建验证）
bash scripts/pies-ops.sh upgrade --tag <新版本标签> --auto-rollback
# 或升级到 master 最新版：
bash scripts/pies-ops.sh upgrade --branch master --auto-rollback

# 5. 手动回滚到升级前版本（跳过交互确认可加 --yes）
bash scripts/pies-ops.sh rollback
```

  - **Windows（PowerShell）常用命令**：

```powershell
# 1. 一致性备份
powershell -ExecutionPolicy Bypass -File .\scripts\pies-ops.ps1 backup -Keep 7

# 2. 只读完整性校验
powershell -ExecutionPolicy Bypass -File .\scripts\pies-ops.ps1 verify -Archive .\backups\pies-backup-<timestamp>-<version>.tar.gz

# 3. 一致性恢复（加 -RestoreEnv 可强制覆盖现有 .env，配合 -DeployConfig 恢复宿主机 pies.toml）
powershell -ExecutionPolicy Bypass -File .\scripts\pies-ops.ps1 restore -Archive .\backups\pies-backup-<timestamp>-<version>.tar.gz

# 4. 升级到指定版本或 master 最新版
powershell -ExecutionPolicy Bypass -File .\scripts\pies-ops.ps1 upgrade -Tag <新版本标签> -AutoRollback
# 或升级到 master 最新版：
powershell -ExecutionPolicy Bypass -File .\scripts\pies-ops.ps1 upgrade -Branch master -AutoRollback

# 5. 手动回滚到升级前版本（跳过交互确认可加 -Yes）
powershell -ExecutionPolicy Bypass -File .\scripts\pies-ops.ps1 rollback
```

  - **Git 仓库前提提醒**：`pies-ops` 的 `upgrade` 依赖 Git 仓库。若首次安装时本机未装 `git`、脚本是通过压缩包解压安装的，请先备份数据（执行 `pies-ops backup` 或保留 `data/` 与 `.env`），再重新克隆或替换代码目录后执行 `docker compose up -d --build`。

- **数据库向前升级与防降级护栏**：
  - 平台采用轻量自研版本化迁移运行器（`iesplan.migrations` + `schema_migrations` 表）并在单事务内按序幂等执行，只保留面向近期版本的向前升级脚本并按需退役过旧脚本，**不维护复杂的数据库反向 `downgrade` 逻辑**。
  - 若旧版本代码误连已升级的高版本数据库（存在当前代码不识别的未来迁移记录），启动阶段直接抛出 `FutureMigrationError` 阻断带病运行，须先通过 `pies-ops rollback` 或 `restore` 回退到匹配快照；若既有旧库低于当前最低可直升基线，则抛出 `UnsupportedUpgradePathError` 提示先经中间过渡版本升级。
- **官方套件启动期增量收敛**：升级镜像重启时，`bootstrap_official_suite()` 自动比对 `/app/official-suite/manifest.json` 声明的版本/修订与 `compatibility.pies` 元数据——未变化时直接跳过逐项安装与构建；有新增、新版或同版本兼容声明刷新时仅增量更新未禁用的官方 `offline_import` 制品，**严格尊重管理员已手动停用/卸载的制品不强行复活，且保留每位成员既有启用/停用偏好**。
- **升级与恢复演练**：恢复演练须通过正常公开读取链路（项目列表、任务结果与 `/api/admin/health`）验证代表性项目、任务快照与封存结果，不靠直接修补磁盘路径验证。
