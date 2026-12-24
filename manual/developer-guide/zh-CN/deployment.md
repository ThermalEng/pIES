# 部署与运行

> 文档状态：生效蓝图；规范版本：`1.3.0`；上位规范：[架构宪法](ARCHITECTURE_CONSTITUTION.md)

## 运行环境边界

pIES 的构建、测试、格式化、数据库迁移验证及浏览器端到端验收统一在 Docker 容器内完成，宿主机不安装应用运行依赖，仅保留 Docker 引擎、部署配置（或开发源码仓库）与受控数据目录。

## 统一部署配置

控制面服务及临时容器执行策略共用同一份 TOML 部署配置文件（默认位于 `backend/deploy/pies.toml`，镜像内路径 `/app/deploy/pies.toml`），由组合根在启动时解析为不可变类型化配置：

- **配置覆盖优先级**：代码显式传入 ＞ 环境变量 `PIES_DEPLOY_CONFIG_FILE` 指向的挂载文件 ＞ 包内默认文件；应用运行参数不接受零散环境变量覆盖，避免配置多头维护。
- **默认值唯一源**：任务并发槽位、超时上限、求解与容器资源策略及新建表单默认初值（前端通过 `GET /api/deployment/defaults` 读取）仅在此文件维护。
- **敏感信息与编排参数**：数据库凭证、`PIES_SECRET_KEY` 等密钥、镜像源与版本号、容器端口与网络编排仍由环境变量或部署平台注入，禁止提交到仓库默认配置。

## Docker Compose 双编排架构（`1.3.0`）

为同时兼顾最终用户的零编译极速部署与开发者的本地源码迭代，pIES 明确分离**预构建镜像分发编排**与**源码开发构建编排**，两者共享同一五容器运行拓扑（默认 Web 入口 `http://localhost:8080`，固定 Compose 项目名 `pies`）：

- **用户分发编排（`deploy/docker-compose.release.yml`，安装落盘为用户目录 `docker-compose.yml`）**：
  - **纯 `image:`、零 `build:` 字段**，宿主机无需安装 `git` 或克隆源码，安装目录仅包含 `docker-compose.yml`、`.env`、`scripts/pies-ops.*` 与 `./data`；
  - 6 个运行镜像由 `.env` 中的 `${PIES_IMAGE_PREFIX}`（4 个自有镜像）、`${PIES_INFRA_PREFIX}`（`postgres:16-alpine` / `redis:7-alpine`）与 `${PIES_VERSION}` 统一驱动，且必需凭证（`PIES_DB_PASSWORD`、`PIES_SECRET_KEY`、`PIES_DEFAULT_ADMIN_PASSWORD`）强制要求在 `.env` 显式注入（拒绝以公开开发默认凭证启动）；
  - 请在包含 `docker-compose.yml` 与 `.env` 的部署目录内直接执行 `docker compose up -d`（若从其他路径调用，须显式设置 `PIES_HOST_DEPLOY_DIR` 与 `PIES_JOB_RUNNER_HOST_STAGE_ROOT`，并配合 `--project-directory` 指向部署目录）；
  - `plugin_base` 服务拉取 `${PIES_IMAGE_PREFIX}/pies-plugin-base:${PIES_VERSION}`，`job_runner` 同步通过 `PIES_JOB_RUNNER_PLUGIN_BASE_IMAGE` 与 `PIES_JOB_RUNNER_REQUIRED_IMAGES` 指向同一完整镜像引用，用户直接执行 `docker compose up -d` 即可全离线完成官方基础套件初始化；
  - 声明 `PIES_COMPOSE_SCHEMA_VERSION=1` 与 `PIES_AUTO_UPGRADE_ENABLED=true`，并通过 `PIES_JOB_RUNNER_HOST_DEPLOY_DIR` 向 `job_runner` 声明受控宿主机部署目录路径供应用内一键自动升级使用。
- **开发构建编排（仓库根目录 `docker-compose.yml`）**：
  - 面向开发者本地修改源码构建与 CI 回归测试（含 `build:`，`backend` 默认构建 `test` 目标，不开启应用内自动升级），源码或 `Dockerfile` 变化后执行 `docker compose up -d --build`。

常驻服务收敛为五个核心容器（另配一次性初始化容器 `plugin_base`）：

- `web`：静态前端站点、内置帮助中心与官方 MCP Skill 包（`nginx`）；
- `backend`：统一控制面进程——承担同步 HTTP API、权限与事务、编辑态快速校验、IO 编排、异步计算资源调度及管理员系统更新检查（内部划分 HTTP 请求线程与长时调度/大文件 IO/镜像构建线程，确保请求线程不卡死）；
- `job_runner`：容器编排代理服务——暴露固定受控业务操作契约（插件构建与清理 `build_plugin` / `delete_plugin_image`、临时计算阶段 `start_stage` / `inspect_stage` / `stop_stage` / `cleanup_stage`，以及镜像分发模式下的受控系统升级 `start_system_upgrade` / `inspect_system_upgrade`），负责构建插件镜像、拉起/回收临时断网计算容器，以及在管理员显式触发时拉起独立一次性升级容器；
- `postgres`：权威关系数据库（任务队列、快照、进度与结果索引均以关系数据库为权威源）；
- `redis`：可重建运行态缓存（非任务调度必需权威源）。

**任务并发配置**：实际计算并发由部署配置 `[worker]` 中的槽位上限与宿主机容器资源共同控制；各计算步骤均以独立临时断网容器运行，在状态与有效产物持久化后清理容器与临时文件，不再部署独立的常驻 `compute_worker` 与 `io_worker` 守护进程；`evaluators[]` 在有可行解后并联运行且相互故障隔离。

**空库启动注意**：首次初始化空数据库时，应由单 `backend` 控制面实例完成建表、迁移与内置身份播种；如初始化失败，先排查日志与库状态。

### 移动或重命名部署目录

两套 Compose 文件均固定项目名称为 `pies`，迁移部署目录前建议先停止现有容器再在新路径启动：

```bash
docker compose down
# 移动或改名目录后在新目录执行（镜像模式用 up -d；源码开发模式加 --build）
docker compose up -d
```

`./data` 目录下的持久化数据随部署目录整体移动保留。若存在早期的遗留 Compose 项目名，先通过 `docker compose ls -a` 确认，再执行 `docker compose -p <旧项目名> down --remove-orphans` 清理旧容器引用。

## 预构建镜像双体系分发与打包流水线

### 国内外四仓体系与多架构支持

pIES 同时提供国内与国际两套免登录公开镜像仓库，全部自有与配套基础镜像统一发布 **`linux/amd64` + `linux/arm64`** 双架构 OCI Image Index（兼顾 x86_64 服务器/PC、Apple Silicon Mac 与 ARM Linux）：

| 角色 | 平台 | 仓库前缀（两段命名） | 托管镜像 |
|---|---|---|---|
| **国内主仓** | 腾讯云 TCR 个人版 | `ccr.ccs.tencentyun.com/pies` | `pies-backend`、`pies-web`、`pies-job-runner`、`pies-plugin-base`、`postgres`、`redis` |
| **国内备仓** | 阿里云 ACR 杭州个人版 | `crpi-ty6fp8mdtqs2ifv2.cn-hangzhou.personal.cr.aliyuncs.com/pies` | `pies-backend`、`pies-web`、`pies-job-runner`、`pies-plugin-base`、`postgres`、`redis` |
| **国外主仓** | GitHub Container Registry (GHCR) | `ghcr.io/thermaleng` | `pies-backend`、`pies-web`、`pies-job-runner`、`pies-plugin-base` |
| **国外备仓** | Docker Hub | `docker.io/wcysylmc666` | `pies-backend`、`pies-web`、`pies-job-runner`、`pies-plugin-base` |

- **基础设施镜像国内全托管**：`postgres:16-alpine` 与 `redis:7-alpine` 经独立流水线（`.github/workflows/sync-base-images.yml`）多架构无损同步至 TCR 与 ACR，使国内用户全部 6 个镜像均走单一商业云源，彻底脱离不稳定的公共镜像站；国际源直接使用 Docker Hub 官方 `postgres:16-alpine` 与 `redis:7-alpine`。
- **客户端自动回退顺序**：中国大陆模式（`cn`）按 `TCR → ACR → GHCR` 顺序探测回退；国际模式（`global`）按 `GHCR → Docker Hub` 顺序探测回退。国内第三方插件如需安装额外 `requirements.txt`，仍通过 `.env` 的 `PIES_PIP_INDEX_URL` 指向国内 PyPI 镜像源。

### 发布流水线（Build Once, Sync Everywhere）

镜像发布流水线（`.github/workflows/release-images.yml`）**仅在推送正式版本标签 `v*`（或手动 `workflow_dispatch`）时触发**，严禁多次重复编译，确保全网四个仓库的镜像 Digest 比特级一致：

1. **原生双架构并行构建**：分别在 `ubuntu-latest`（`linux/amd64`）与 `ubuntu-24.04-arm`（`linux/arm64`）原生构建 4 个自有镜像并按摘要推送至 GHCR（禁用 `provenance` 与 `sbom` attestation，避免国内个人版仓库对 OCI attestation manifest 的兼容故障）；
2. **合并多架构候选清单**：通过 `docker buildx imagetools create` 合并双架构 Manifest Index 并打 GHCR 候选标签；
3. **纯镜像冷启动冒烟验收**：独立 Job 仅使用 `deploy/docker-compose.release.yml` 从 GHCR 拉取候选镜像执行空库冷启动验收，验证 `/api/readyz` 就绪及离线官方基础套件全部通过断网自检；
4. **正式打标与四仓无损同步**：冒烟验收通过后，在 GHCR 正式发布 `vX.Y.Z` 与 `latest` 双标签，并使用 `skopeo copy --all` 将同一多架构 Manifest 无损同步至腾讯云 TCR、阿里云 ACR 与 Docker Hub（附带重试机制应对跨境网络抖动）。

### 镜像分层与升级增量最小化规范

为将常规小版本升级的拉取体积压缩至 **5–15 MB**，四个 Dockerfile 必须遵守以下分层原则：

1. **跨镜像共享锁定底座**：`backend/Dockerfile`、`job_runner/Dockerfile` 与 `docker/Dockerfile.plugin-base` 统一锁定同一多架构 `python:3.12-slim` 摘要（`PYTHON_BASE_IMAGE`），避免上游浮动标签漂移导致用户宿主机重复下载多份基础系统；并通过跨版本共享的 Registry BuildKit 缓存保持未变动层在独立发版之间稳定复用；
2. **`backend/Dockerfile` 拆分 `runtime` 与 `test` 多阶段目标**：
   - 发布镜像只构建 `target: runtime`，彻底剥离 `backend/pyproject.toml` 中的 `dev` 依赖（`pytest`、`ruff`、`docker` SDK、`highspy`）与 `backend/tests/`（减少约 100–200 MB 并收紧运行边界）；CI 与本地测试继续使用 `target: test`；
   - **禁止**在依赖层执行 `pip install --upgrade pip`（避免上游 pip 小版本变动击穿整层依赖缓存）；
   - 按变更频率由低到高分层：`python:3.12-slim` + `libpq5` → 重型稳定科学计算依赖（`numpy`、`scipy`、`psycopg[binary]`、`openpyxl`）→ 轻量应用框架依赖 → `contracts/` + `manual/` + 离线 `official-suite/` → 业务代码 `backend/iesplan/` + `backend/deploy/` + `pip install --no-deps .`；
3. **`pies-plugin-base` 与 `pies-job-runner` 低频零下载**：`docker/Dockerfile.plugin-base` 将 `numpy`/`pyyaml` 与 `highspy`/`highspy-extras` 分层；`pies-job-runner` 仅在代理或升级器代码变动时更新，常规业务版本升级直接命中本地缓存；
4. **`pies-web` 静态层分离**：`frontend/Dockerfile` 将 `nginx.conf` 与法务文件置于编译产物 `dist/` 之前，升级时仅拉取数 MB 静态包增量。

### 标准 OCI 版本元数据标签（直查 Docker 仓库、官网零耦合）

每次发版构建自动为 `pies-backend` 写入标准与命名空间化 OCI Labels：

- `org.opencontainers.image.version`：语义化产品版本（如 `2.1.0`）；
- `org.opencontainers.image.created`：ISO 8601 UTC 构建时间戳；
- `fun.maopao.pies.release-tag`：对应 Git 发布标签（如 `v2.1.0`）；
- `fun.maopao.pies.compose-schema`：编排结构兼容主版本（正整数字符串，当前为 `"1"`）；
- `fun.maopao.pies.min-upgrade-from`：允许直接升级到本版本的最低产品版本号（默认 `"2.0.0"`；未来跨主版本退役旧迁移脚本时用于拉镜像前阻断跳级升级）。

**同源版本检测与版本锁定**：

- 官网（`pies.maopao.fun`）仅托管几乎不变的引导文件（`install.sh`、`install.ps1`、`docker-compose.yml`、`pies-ops.*`），无需随日常小版本发布同步修改；
- 新版本检测直接走标准 OCI Distribution v2 匿名 Bearer 拉取协议，查询用户当前所选镜像仓库中 `pies-backend:latest` 的 Manifest 与 Config Blobs Labels（仅 2–3 次轻量只读请求、总流量不足 5 KB、不下载任何镜像层），确保**只有当目标仓库的新版镜像已同步就绪时才提示更新**，彻底消除 Git Tag 抢跑竞态，且天然适配内网私有仓库；
- 一键安装脚本默认拉取 `:latest` 启动，拉取完成后直接读取本地镜像的 `fun.maopao.pies.release-tag` 自动将具体版本 `PIES_VERSION=vX.Y.Z` 锁定写入 `.env`（并本地补打 `:vX.Y.Z` 标签，零额外流量），避免用户日后误执行 `docker compose pull` 在无备份下静默跨版本升级。

## 开发者日常验证流程

1. 按变更范围构建并启动测试容器，遵循[前端验收分工](frontend.md#浏览器探索与自动回归)选择验证内容：
   - **纯文档改动**：构建前端帮助中心并校验目录链接、Markdown 解析与示例测试；
   - **后端改动**：在 Docker 中运行受影响模块、Application/API/调度与容器执行测试，涉及持久化或迁移时使用真实 PostgreSQL 验证；
   - **前端或交互改动**：运行逻辑单测并在隔离 Docker 栈执行 Playwright 真实浏览器回归（测试环境使用独立 Compose 项目与数据卷，不混用开发数据）；
   - **镜像与编排改动**：分别验证开发 `docker-compose.yml` 与发布 `deploy/docker-compose.release.yml` 的冷启动与 `/api/readyz` 就绪。
2. 测试完成后及时清理临时测试容器与测试生成的镜像（保留基础镜像），释放磁盘空间。

## 临时计算容器隔离与资源观测

- **按文件交接与不可变节点划分容器**：只在需要计算隔离、资源控制或第三方可替换的计算环节（`data_generator`、`generator`、`solver`、`evaluator` 及一体化 `algorithm`）建立临时容器边界；设备方程解析、单位换算、装配校验与纯函数库保持为可复用 Python 库，不盲目拆成容器间调用。
- **全步骤断网容器隔离**：计算环节由 `backend` 经 `job_runner` 固定业务接口拉起独立一次性容器执行：默认 `--network=none` 与独立 CPU/内存限额，无数据库/对象存储凭证与宿主机代码目录权限；仅按步骤只读挂载 `/work/in` 冻结输入与可写挂载 `/work/out` 声明输出，容器生命周期严格遵循统一顺序：

```text
启动容器 → 独立执行 → 自然退出 / 取消 / 超时 → 收集退出状态与声明输出 → 持久化有效产物 → 清理容器与临时文件
```
- **构建与运行分离及三阶段网络隔离**：插件基础镜像（`pies-plugin-base`）与声明了 `requirements.txt` 的插件在受控构建阶段允许拉取依赖（且后者仅使用单一 `--index-url`）；无额外依赖的插件镜像构建强制 `--network=none`；`job_runner` 的 `build_plugin` 流程在独立执行单元中基于官方基础镜像生成插件计算镜像（避免阻塞 HTTP 请求与计算调度，超时采用简单执行单元终止机制，不深入 Docker SDK 私有对象、底层 socket 或响应流内部），全部插件自检与任务运行期均强制 `--network=none`，严禁联网或动态下载依赖；计算可追溯性依靠冻结生成的不可变输入文件、快照与持久化产物保障，不强行要求一次即毁的容器运行环境不可变，清理失败仅记告警而不污染业务结论。
- **固定业务级容器接口**：`backend` 与所有临时计算容器均不直接挂载宿主机 `/var/run/docker.sock`，容器编排统一收口于 `job_runner` 固定受控业务操作契约，不透传通用 Docker 参数或任意宿主机路径。
- **资源限额与 OOM 状态观测**：系统不设定统一的固定内存上限，部署者依据宿主承载力配置容器限额与部署策略。通过容器元数据读取 CPU/内存限额与 `State.OOMKilled` 状态并在任务详情展示；无法读取时记为未知，不阻断运行。确认发生 OOM 或 `MemoryError` 时任务按资源耗尽失败并释放槽位，不自动在相同资源下重试或擅自修改模型/精度掩盖问题。

## 生产安全基线

生产环境上线前必须核对：

1. 设置高强度且唯一的 `PIES_SECRET_KEY`；
2. 注入随机初始管理员密码并在首次登录后修改；
3. 替换默认数据库凭证，禁止开发默认密码进入生产；
4. 在可信反向代理层启用 HTTPS，并限制数据库、Redis、对象存储、`job_runner` 及管理端口的外部访问；
5. 制定数据目录、卷容量、备份周期与恢复演练责任机制。

## 启动期初始化与扩展部署策略

1. **空库冷启动与开发库重建**：空库冷启动由单 `backend` 控制面实例完成建表、迁移与内置身份播种；开发态如清理重建，先 `docker compose down` 清空测试库目录再冷启动。
2. **插件基础镜像与离线官方基础套件**：无论通过分发编排拉取预构建的 `pies-plugin-base` 还是在开发编排中本地构建，一次性 `plugin_base` 服务就绪后，`backend` 镜像内附的 `/app/official-suite/`（由 `PIES_OFFICIAL_SUITE_DIR` 指向）会在首次冷启动时通过标准导入流程安装官方基础设备原型，并经标准构建与断网自检流程安装官方基础数据生成器与核心求解、评价插件。
3. **可选独立公共市场与无状态投稿网关**：若需联网生态或自建团队市场，可单独部署静态市场目录（`market/`）及独立无状态投稿网关（`market_gateway/`）；随后由管理员在「扩展中心 → 源与审批」（`/custom?tab=admin`，旧路径 `/admin/ecosystem` 自动重定向）切换 `market_mode = "online"`。
4. **单当前生效版本升级策略**：按 `(kind, stable_id)` 仅保留 **1 个当前生效版本**，升级或停用下架直接替换生效条目并尽最大努力清理旧镜像；平台不保证制品变更后尚未执行相关计算阶段的在途任务能够继续完成。

## 健康检查、备份、升级、回滚与应用内自动升级

### 健康检查与分层诊断

`healthz` 仅反映进程存活；`readyz` 聚合检查数据库、存储与 `job_runner` 代理连通性；管理员运维接口 `GET /api/admin/health` 同步暴露数据库迁移状态（`migrations`）与官方内置套件同步/兼容状态（`official_suite`，含已禁用官方制品与不兼容旧制品告警）。故障排查按 `容器状态 → healthz → readyz 失败项 → /api/admin/health → 模块日志（关联 request/task/attempt ID）` 逐级定位。

### 单机一键一致性运维工具（`scripts/pies-ops.sh` / `scripts/pies-ops.ps1`）

- 遵循零宿主机运行依赖约定（仅依赖 Docker / Docker Compose v2 与系统内置 `tar`），Linux/macOS（兼容 macOS 默认 Bash 3.2）与 Windows（PowerShell 5.1/7+）双端生成 **100% 跨平台互通的 `ies.ops-backup@1.0.0`** 归档包（含 `manifest.json` 契约清单、PostgreSQL `pg_dump -Fc` 逻辑快照 `db.dump`、受管对象目录 `objects.tar.gz` 及 `.env` / 可选 `--deploy-config` 指定的宿主机自定义 `pies.toml`，外层附伴生 `.sha256` 校验文件，自动排除 `./data/stages` 与 `./data/redis` 可重建缓存）。
- **自动识别部署模式**：
  - **预构建镜像模式（默认推荐，无需 Git）**：`pies-ops upgrade --tag <vX.Y.Z> --auto-rollback` 先不停服 `docker compose pull` 预拉目标版本镜像，再打 `pies-rollback-*` 旧镜像标签并停写生成一致性快照，更新 `.env` 中的 `PIES_VERSION` 并执行 `docker compose up -d` 验收 `/api/readyz`，失败时秒级切回旧版本与快照；
  - **源码开发模式**：仓库存在 `.git` 与 `backend/Dockerfile` 时继续支持 `--tag` / `--branch` 拉取代码并 `--build` 重建。
- **Linux / macOS（Bash）常用命令**：

```bash
# 1. 一致性备份（短停 web+backend 冻结写入面，完成后自动拉起并校验 /api/readyz）
bash scripts/pies-ops.sh backup --keep 7

# 2. 只读完整性校验（外部 .sha256 + manifest.json + objects.tar.gz + pg_restore --list）
bash scripts/pies-ops.sh verify backups/pies-backup-<timestamp>-<version>.tar.gz

# 3. 一致性恢复（空目录自动先还原 .env → 自动生成 pre-restore 兜底快照 → 单事务清库并还原 DB → 原子替换 /data/objects）
bash scripts/pies-ops.sh restore backups/pies-backup-<timestamp>-<version>.tar.gz

# 4. 升级到指定版本（镜像模式无需 Git，先预拉再停写切换并支持自动回滚）
bash scripts/pies-ops.sh upgrade --tag <新版本标签> --auto-rollback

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

# 4. 升级到指定版本
powershell -ExecutionPolicy Bypass -File .\scripts\pies-ops.ps1 upgrade -Tag <新版本标签> -AutoRollback

# 5. 手动回滚到升级前版本（跳过交互确认可加 -Yes）
powershell -ExecutionPolicy Bypass -File .\scripts\pies-ops.ps1 rollback
```

### 应用内新版本告警与设置页一键自动升级

面向预构建镜像部署的管理员，平台提供浏览器内版本检测提醒与受控一键自动升级闭环：

1. **权限与模式边界**：
   - 版本检查与升级接口归口于 `/api/admin/system/...`（`GET /api/admin/system/update-status`、`POST /api/admin/system/upgrade`、`GET /api/admin/system/upgrade`），**仅限交互式管理员（`admin`）会话访问**，普通成员不可见且 MCP 凭证永久屏蔽；
   - 仅当运行于预构建镜像模式且显式开启 `PIES_AUTO_UPGRADE_ENABLED=true` 时允许触发一键升级；开发源码模式只读展示版本信息、禁用一键升级按钮；
   - **断网/内网静默容错**：无法访问远端 Registry 时仅返回不可达状态，不弹窗报错、不影响任何建模与计算功能。
2. **版本检测与前端引导**：
   - 后端按低频缓存（默认 12 小时，支持手动强制刷新）直查当前所选镜像仓库中 `pies-backend:latest` 的 OCI Labels，比对本地 `iesplan.__version__`；
   - 检测到新版本时，管理员工作台顶栏显示非阻断更新告警条（支持“忽略当前版本”），点击跳转至 **「系统设置」→「系统版本与更新」** 面板；
   - 面板展示当前版本、最新版本、构建时间、更新日志外链（国内跳 Gitee / 国际跳 GitHub）与当前镜像源（支持在 TCR / ACR / GHCR / Docker Hub 间切换）；
   - **升级前置门禁**：存在运行中计算任务（`active_tasks_count > 0`）时阻断升级，避免中断在途求解；当目标版本 `fun.maopao.pies.compose-schema` 高于本地 `PIES_COMPOSE_SCHEMA_VERSION` 时，拒绝覆盖用户 `docker-compose.yml` 并改为展示终端升级指引。
3. **一次性独立 `pies-updater` 容器（规避容器自杀）**：
   - `backend` 仍严格不挂载 `/var/run/docker.sock`；管理员确认升级后，`backend` 调用 `job_runner` 的受控 `POST /v1/system/upgrade` 接口；
   - `job_runner` 仅操作显式绑定的宿主机部署目录（`PIES_JOB_RUNNER_HOST_DEPLOY_DIR`），直接复用 `pies-job-runner` 镜像（内嵌静态 `docker` CLI 与 `compose` 插件，不新增第 5 个自有镜像）拉起**脱离 Compose 生命周期的一次性独立容器 `pies-updater`**，并将阶段进度与日志摘要实时写入 `/data/system/upgrade-status.json`：
     - `pulling`：不停服预拉目标版本镜像（当前源失败自动切备源；失败即中止，业务零影响）；
     - `backing_up`：为当前应用及已就绪插件镜像打 `pies-rollback-*` 标签，短停 `web` + `backend` 生成标准 `ies.ops-backup@1.0.0` 一致性快照；
     - `switching`：原子更新 `.env` 中的 `PIES_VERSION`（及所选镜像源前缀），执行 `docker compose up -d` 切换容器栈；
     - `verifying`：探测新 `backend` `/api/readyz` 就绪（含数据库迁移与官方套件收敛）→ 成功则记 `succeeded` 并自清理退出；失败或超时则**自动回滚**（还原旧 `.env`、恢复 `pies-rollback-*` 镜像、单事务还原数据库与原子替换 `/data/objects`、拉起旧栈）并记 `rolled_back` 与失败原因。
   - 前端在切换停服窗口（约 15–30 秒）自动容忍短暂 `502`/网络中断并持续轮询，待新版本就绪后展示升级结果与备份归档路径并引导一键刷新页面。

### 数据库向前升级、防降级护栏与官方套件收敛

- **数据库按公开版本段向前升级与防降级护栏**：
  - 平台采用轻量自研版本段迁移运行器（`iesplan.migrations` + `schema_migrations` 表），以 `2.0.0` 为首个公开基线按公开版本先后顺序幂等链式执行（跨多版升级依次执行全部中间公开版本段，全新空库建表后直接登记当前基线水位），**不维护复杂的数据库反向 `downgrade` 逻辑**；支持 `python -m iesplan.migrations --precheck` 只读预检（护栏、在途任务排空与受影响草稿清单）、`--apply` 显式执行与 `--print-min-upgrade-from` 单源读取最低前置版本。
  - 若旧版本代码误连已升级的高版本数据库（存在当前代码不识别的未来迁移记录），直接抛出 `FutureMigrationError` 阻断带病运行，须先通过 `pies-ops rollback` 或 `restore` 回退到匹配快照；若既有旧库低于当前最低可直升基线，则抛出 `UnsupportedUpgradePathError` 提示先经中间过渡版本升级。
- **官方套件启动期增量收敛**：升级镜像重启时，`bootstrap_official_suite()` 自动比对 `/app/official-suite/manifest.json` 声明的版本/修订与 `compatibility.pies` 元数据——未变化时直接跳过逐项安装与构建；有新增、新版或同版本兼容声明刷新时仅增量更新未禁用的官方 `offline_import` 制品，**严格尊重管理员已手动停用/卸载的制品不强行复活，且保留每位成员既有启用/停用偏好**。
- **升级与恢复演练**：恢复演练须通过正常公开读取链路（项目列表、任务结果与 `/api/admin/health`）验证代表性项目、任务快照与封存结果，不靠直接修补磁盘路径验证。
