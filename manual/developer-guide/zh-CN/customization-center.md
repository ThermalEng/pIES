# 模型与算法扩展指南

> 文档状态：生效规范；产品版本：`2.0.0`；上位规范：架构宪法；相关格式：[设备模型 YAML 与设备原型包](formats/device-model-yaml.md)、[算法插件包](formats/algorithm-plugin-package.md)、[计算配置](formats/calculation-config.md)

本指南规定自包含设备原型（`.device.yaml` / `.device.zip`）、分层设备库管理、算法插件包与独立公共市场 **pIES Market** 的长期交付标准、市场索引与无状态投稿契约、身份与单当前生效版本模型、正交运行模式与审批机制及安全隔离边界。

## 核心架构定位

模型与算法生态由**本地管理（`ThermalEng/pIES`）**与**独立公共市场（`ThermalEng/pIES-Market`）**共同构成：

- **本地设备原型库与插件管理**：在 pIES 实例内分层管理自包含工程设备原型（`ies.device-model`，经身份分类/`properties`/`interfaces`/`economics` 双向同步表单、在线 YAML 编辑器以及单文件 `.device.yaml` 与完整原型包 `.device.zip` 导入/导出统一校验生成；表单按当前顺序动态显示费用项与 `equations.relations[]` 编号，原样保留既有内部 ID，仅新增条目分配唯一 ID，并支持本设备端口/参数/中间变量光标快捷插入）与算法插件（`ies.algorithm-plugin` ZIP 经受控镜像构建、断网自检与单向容器流水线执行）。全仓公开契约 `.schema.json` 单一事实源维护于 `contracts/schemas/`，插件以零私有 SDK 依赖、跨语言平权的直接命令进程运行。
- **pIES Market（公共市场）**：与各 pIES 部署实例解耦，由静态 JSON 索引（`index.json`）、制品分发与同源纯静态浏览/下载页（免登录筛选、查看工程选型规格/说明/许可证/`sha256` 并直接下载离线 `.device.zip` 或 `.algorithm.zip` 包），以及独立可自托管的极薄无状态投稿网关组成。公共市场**不得成为 pIES 本地计算的运行依赖**——市场关闭、不可用或断网时，本地已安装的设备原型、插件与离线导入导出功能均不受影响。
- **公开契约来源**由 pIES 的 `contracts/` 统一维护。独立 Market 在 `contracts.ref` 中指定 pIES 的完整提交 SHA，PR 校验和静态发布均只读挂载该版本的契约目录。升级时只更新引用。静态站点和离线安装运行时无需访问源码仓库。
- **「模型与算法」页面内“设备模型 vs 算法插件”分栏与管理后台分工**：统一入口（`/custom`）内部按工程心智模型将**设备原型选型库**与**软件算法插件**彻底分开展示，包含以下核心视图：
  - **「市场与已安装」**（含 URL 持久化的**「设备模型」**与**「算法插件」**两个独立子视图）：
    - **设备模型子视图（工程选型与设备库中心）**：采用工程设备选型卡片网格，直接呈现设备原理示意图（`assets/*`）、输入→输出端口能流与介质、需外部绑定的 `predefined` 数据槽、关键默认技术参数与按地区分键的 `regional_economics` 摘要，支持按 6 大工程功能类（`category`）、通用/专有分层（`tier`: `generic` / `specialized`）、能源介质（`carriers`）、是否含默认经济参数、自由标签（`tags`）及安装状态检索筛选，并在已安装条目上提供成员级**星标置顶（`pinned`）**与**画布选框常驻（`in_palette`）**快捷开关；二级详情页（`/custom/artifacts/device_model/:artifactId`）除双语 `README` / `CHANGELOG` 与配图画廊外，还提供完整端口/方程/分地区经济参数表；
    - **算法插件子视图**：面向五类软件计算插件（`data_generator` 数据生成器 / `generator` 求解包生成器 / `solver` 求解器 / `evaluator` 评价器 / `algorithm` 一体化算法），聚焦版本、`consumes` / `produces` 数据契约匹配、生成器/求解器数学模型能力声明（`math_model`）、评价器静态 `indicators` 摘要、许可证、`sha256` 与二级说明/数学能力/参数 Schema/参考因子预设详情页；
    - 两类子视图均统一标注三类主状态：**`远端`**（仅联网模式可见）、**`本地（未安装）`**（本地目录 `ready` 但当前成员未安装启用）、**`本地（已安装）`**（当前成员已安装进个人设备库或插件目录）。
  - **「我的创作/草稿」**：承载个人自包含设备原型编辑（表单/YAML/文件导入导出、草稿保存与入库发布，以及从项目画布「另存为设备库原型」沉淀的专有设备）与个人向本地提交设备原型或算法插件的后台状态（`pending_approval` 待审批 / `building` 构建自检中 / `ready` 可用 / `build_failed` 构建或自检失败 / `disabled` 已停用）及诊断记录。
  - **管理后台（`/admin`）**：集中承载两个正交实例开关（运行模式 `market_mode` 与本地上传审批 `local_upload_requires_approval`）、市场索引与投稿网关地址、可选 `pip_index_url` 镜像/内网源、待审批队列，以及本地目录条目的启停与卸载清理。

## 身份、命名空间归属与单当前生效版本模型

### 稳定命名空间与所有权规则

| 来源类别 | 稳定标识格式 | 所有权、投稿转换与版本规则 |
|---|---|---|
| 官方 Market 制品 | `ies.<type>.<slug>` | 保留给官方维护与官方发布；每 `(kind, stable_id)` 在实例目录仅保留 1 个当前生效版本或发布 `revision` |
| 单实例本地个人自建草稿 | `user.<public_namespace>.<type>.<slug>` | `public_namespace` 为系统分配的 12 位随机 Base32 字符串（60 bit 熵），终身不变，用于单实例自建与跨实例离线导包防撞名及账号名脱敏 |
| 公共市场社区/厂家制品 | `<publisher>.<type>.<slug>` | 投稿公共市场时统一收敛为可读 `<publisher>` 前缀；首次审核通过时在市场仓库静态文件 `publishers.yaml` 登记 `<publisher>` 与经验证并同意公开的维护者邮箱，后续仅 `main` 当前登记邮箱可发布或更新该命名空间制品；官方 `ies` 可在 `publishers.yaml` 可选登记公开联系邮箱，但仍禁止外部经投稿网关提交 `ies.*` |

- **跨实例保留原始身份与版本**：从公共市场下载或通过离线包导入制品时，**原样保留其稳定 ID 与发布方分配的版本或整数 `revision`**（`.device.yaml` 正文不内嵌版本字段，发布 `revision` 由包内 `meta.yaml`、市场索引或导入参数携带；无 `meta.yaml` 的裸 `.device.yaml` 或本地 `.device.zip` 导入默认记为 `revision = 1` 或按导入参数指定），绝不重新编号。
- **冲突拒绝与显式覆盖升级**：本地目录按 `(kind, stable_id)` 仅维护 **1 个当前生效版本**：同一 `(kind, stable_id, version/revision)` 重复提交直接按 `409` 冲突拒绝（**严禁自动改名、自动递增修订号或静默覆盖**）；若提交同一 `(kind, stable_id)` 的新版本或新 `revision`，则按显式**覆盖升级**处理——原地替换本地目录中的当前生效条目，对算法插件尽最大努力清理旧镜像（清理失败仅记日志告警，不影响新版本使用）。**平台不设多版本共存**：对**设备原型**而言，既有项目中的节点已在拖入时 Copy-on-Drop 内联固化（装配与求解不查设备库），目录覆盖升级仅影响后续新拖入画布的节点，绝不导致既有项目报错或变形；对**算法插件**而言，`CalculationConfig` 与数据集的 `generator_recipe` 均引用精确插件 `version`：覆盖升级后已生成的静态 `DatasetVersion` CSV 与既有不可变快照/结果不受影响，可编辑实例升级统一按[公开契约兼容与数据迁移政策](compatibility-and-migration.md#52-插件--项目实例三入口实例升级机制)执行（官方升级全库迁移、进入项目比对弹窗确认、导入项目官方自动升与非官方逐项弹窗，插件可选在 `plugin.yaml` 中声明容器内 `migration` 迁移脚本）。

### 实例级单版本缓存与快照冻结

- **禁止运行期热加载**：Web、API 与调度控制面进程永不加载或 `import` 用户插件源码；组合根仅在进程启动时静态注册受信任的执行桥接与平台基础能力。
- **实例级单当前生效版本共享 + 成员级安装启用**：底层制品对象与构建好的插件镜像在实例目录按 `(kind, stable_id)` 唯一维护当前生效版本；安装启用状态按**当前成员**独立维护。两类制品的消费边界严格区分：**设备原型**仅在设备库浏览、选框展示与 Copy-on-Drop 拖入画布时按成员已安装条目读取（`id` 与 `revision` 仅写入新节点的非语义只读 `source_prototype` 供溯源，项目不持有对设备库条目的运行期引用）；**算法插件**在数据集 `generator_recipe`（数据管理阶段）或 `CalculationConfig`（任务求解阶段）中按 `(stable_id, version)` 精确引用，不维护多版本共存（插件版本升级后的可编辑实例迁移按[公开契约兼容与数据迁移政策](compatibility-and-migration.md#52-插件--项目实例三入口实例升级机制)执行）。
- **安装即对后续使用可选、设备原型零运行期锁与提交冻结**：仅后台状态为 `ready` 且被当前成员安装启用的制品可在设备库选框、数据生成器配置或计算配置中选用（禁止草稿或未就绪版本）。**设备原型、数据生成器与求解/评价插件的耦合边界严格区分**：设备原型拖入项目画布即通过 Copy-on-Drop 克隆为项目内自包含节点，因此后续设备原型的覆盖升级、停用或卸载**绝不影响既有项目草稿、历史版本与在途任务**；数据生成器产出的序列已物化为不可变 `DatasetVersion` CSV，插件升级、停用或卸载不影响已有数据集版本的预览、绑定与后续优化求解（仅在编辑配方或触发项目整体重新生成时要求精确版本可用）；求解与评价插件则在计算配置中按精确版本引用，任务提交闸门通过后一次性冻结进 `CalcSnapshot`，插件升级、停用与卸载采用直接操作模型（管理员应选择适当操作时机，尚未进入相关计算阶段的在途任务若遇所需插件镜像已不可用则明确报错，已冻结输入与已持久化结果/证据不受影响）。

### 外部完整性校验边界

严格遵守架构宪法“校验只设在真实边界”原则，仅在**公共市场远端下载**入库前核对一次 `index.json` 声明的 `sha256` 并执行归档安全与契约校验；本地上传与离线导入不要求、不校验 `expected_sha256`。

完成上述外部入口校验并写入受管对象存储获得不可变 `ObjectId` 后，pIES 数据库、快照与运行期交接**一律不存储、不重算、不比对 SHA-256**，也不以内容摘要作为业务身份。

## 公共市场索引契约与无状态投稿协议

### 静态市场索引契约（`ies.market-index@1.0.0`）

`ThermalEng/pIES-Market` 构建生成的 `index.json` 是同源纯静态浏览/下载页与各 pIES 客户端共同消费的**唯一公开制品清单契约**（不维护第二套列表）：

```json
{
  "schema": "ies.market-index",
  "schema_version": "1.0.0",
  "generated_at": "2026-12-12T12:00:00Z",
  "artifacts": [
    {
      "id": "acme.device.chp",
      "kind": "device_model",
      "revision": 2,
      "name": { "zh_cn": "燃气热电联产机组", "en_us": "Gas CHP Unit" },
      "description": "自包含燃气热电联产原型，含默认建设/运维费用与典型负荷数据。",
      "publisher": "acme",
      "maintainer_email": "maintainer@acme.example",
      "license": "MPL-2.0",
      "compatibility": { "pies": ">=2.0.0,<3.0.0" },
      "url": "artifacts/acme.device.chp-r2.device.zip",
      "readme_url": "artifacts/acme.device.chp-r2.README.md",
      "device_summary": {
        "category": "conversion",
        "tier": "generic",
        "tags": ["chp", "cogeneration"],
        "asset_origin": "new",
        "carriers": ["electricity", "gas", "heat"],
        "ports": [
          { "id": "gas_in", "type": "in", "carrier": "gas", "unit": "kW", "label": { "zh_cn": "燃气输入", "en_us": "Gas Input" } },
          { "id": "electricity_out", "type": "out", "carrier": "electricity", "unit": "kW", "label": { "zh_cn": "发电输出", "en_us": "Electricity Output" } },
          { "id": "heat_out", "type": "out", "carrier": "heat", "unit": "kW", "label": { "zh_cn": "供热输出", "en_us": "Heat Output" } }
        ],
        "key_properties": [
          { "id": "rated_electric_kw", "value": 1000, "unit": "kW", "label": { "zh_cn": "额定电功率", "en_us": "Rated Electric Power" } },
          { "id": "electric_efficiency", "value": 0.38, "unit": "1", "label": { "zh_cn": "发电效率", "en_us": "Electric Efficiency" } }
        ],
        "has_economics": true,
        "supported_regions": ["CN-Mainland"],
        "regional_economics_summary": {
          "CN-Mainland": {
            "currency": "CNY",
            "quote_region": "CN-Mainland",
            "price_basis": "tax_inclusive",
            "construction": [
              { "id": "equipment", "linear": [{ "property": "rated_electric_kw", "unit_cost": { "value": "4500", "unit": "CNY/kW" } }] }
            ],
            "maintenance": [
              { "id": "routine_om", "kind": "annual_constant", "property": "rated_electric_kw", "unit_cost": { "value": "120", "unit": "CNY/kW/a" } }
            ],
            "energy_tariffs": []
          }
        }
      },
      "sha256": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
      "size_bytes": 28672
    },
    {
      "id": "acme.solver.cbc_mps",
      "kind": "solver",
      "version": "1.0.0",
      "name": { "zh_cn": "CBC MPS 求解器", "en_us": "CBC MPS Solver" },
      "description": "消费标准 MPS 求解包并输出求解器无关原变量解。",
      "publisher": "acme",
      "maintainer_email": "maintainer@acme.example",
      "license": "MPL-2.0",
      "compatibility": { "pies": ">=2.0.0,<3.0.0" },
      "consumes": ["ies.solver-bundle.mps@1.0.0"],
      "produces": ["ies.primal-solution@1.0.0"],
      "math_model": {
        "supported_problem_types": ["lp", "milp"],
        "supported_capabilities": ["linear_objective", "linear_constraints", "integer_vars", "binary_vars"]
      },
      "url": "artifacts/acme.solver.cbc_mps-1.0.0.algorithm.zip",
      "readme_url": "artifacts/acme.solver.cbc_mps-1.0.0.README.md",
      "sha256": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
      "size_bytes": 102400
    }
  ]
}
```

- **版本标识与 `.device.zip` 原子打包**：不新增平行制品 `kind`，设备原型继续使用 `kind: "device_model"` 与正整数 `revision`；构建索引时统一将整个设备源目录打包为 `artifacts/<id>-r<revision>.device.zip`（`sha256` 与 `size_bytes` 覆盖完整 ZIP，确保模型、经济预设、文档与配图原子一致；禁止包含 `data/*.csv`），同时由 `build_index` 从 `.device.yaml` 自动提取只读 `device_summary` 投影，使未安装的远端条目无需预下载整包即可渲染完整工程选型卡片（均不要求在 `.device.yaml` 新增手工摘要字段）：
  - `key_properties` 按 `.device.yaml` `properties` 声明顺序取前 6 项；
  - `ports[]` 与 `key_properties[]` 自动带出可选 `label`（映射自各自 `engineering_semantics.label`，省略时界面回退显示字段 ID）；
  - `supported_regions` 与 `regional_economics_summary`（无经济预设时为 `null`）按地区投影选型成本概览：统一币种 `currency`、`price_basis`、`construction[]`（`{id, fixed?, linear?}`）、`maintenance[]`（`annual_constant` / 含 `schedule_count` 的 `annual_series` / `interface_flow`）与 `energy_tariffs[]`（`{interface, direction, pricing_kind, value?, has_max_capacity_charge}`）。五类算法插件继续使用三段式语义化 `version` 与 `.algorithm.zip`；其中 `kind: evaluator` 且在 `plugin.yaml` 声明了静态 `indicators` 时，`build_index` 自动投影可选 `indicators[]`（`{id, label: {zh_cn?, en_us?}, unit}`）到 `index.json` 供未安装条目展示输出指标概览（其他插件 `kind` 禁止携带该键）；`kind: generator` / `solver` 且在 `plugin.yaml` 声明了 `math_model` 时，`build_index` 同步投影可选 `math_model` 供市场选型与二级详情展示数学能力（其他插件 `kind` 禁止携带该键）。
- **维护者公开联系邮箱与治理分离**：`build_index` 按 `publishers.yaml` 实时向每个上架条目投影可选 `maintainer_email`（未配置邮箱的 `ies` 制品省略该键），供静态市场页与 pIES 扩展中心展示 `mailto:` 联系入口；发布者 `status: suspended` 仅阻止新增或更新投稿（全量构建与存量制品下架不受影响），单个版本下架独立由对应 `meta.yaml` 的 `delisted: true` 控制。
- **下架隔离**：公共市场下架仅将对应条目从远端可分发索引移除（或标记停止分发），**绝不远程自动撤销或破坏各 pIES 实例本地已安装的制品**。

### 极薄无状态投稿与通知网关协议

投稿网关不引入数据库或账号系统，以 GitHub PR 与 `main` 分支作为持久化审核与发布事实源：

1. **公开邮箱知情同意与验证码**：投稿前须显式勾选公开维护者联系邮箱同意（`public_email_consent: true`）；提交邮箱后，网关经 SMTP 发送短期一次性验证码（含公开联系方式温情提醒），并返回受服务端 `MARKET_HMAC_SECRET` 签名、绑定规范化邮箱与随机盐（OTP 验证码仅存 HMAC 摘要）的无状态挑战凭证（可保留简单 OTP 发送冷却或交由部署层限流）；
2. **无状态验权**：提交验证码与挑战凭证完成比对后，签发用途绑定、携带已验证规范化邮箱且短期过期的无状态投稿凭证；主程序仅做无状态代理，不将投稿邮箱写入本机业务数据库或日志；
3. **上传预检、权威归属与版本不可变检查**：携带短期投稿凭证上传 `.device.zip`（本地单文件原型经投稿向导自动补齐 `meta.yaml` 封装为 `.device.zip`）或 `.algorithm.zip` 及投稿说明，网关仅执行基本 ZIP 安全边界（体积/条目上限、路径穿越/软链/禁传文件与媒体安全）与最小路由信封提取（不校验设备/插件领域 Schema、单位词表、内置 CSV 表头或测试结构，完整契约由客户端预检与 `pIES-Market` PR CI 权威把关），并以 `main` 分支精确版本目录判重（已合入 `main` 的版本无论是否下架一律 `409` 拒绝覆盖）及 `main` 当前 `publishers.yaml` 实时核验命名空间维护权（未注册命名空间同时执行单 Open PR 规则防抢注与并发登记冲突）；
4. **新建 PR 或同版本原地更新**：若同 `(id, version/revision)` 无未决 PR，则创建分支并提交新 PR（返回 `201`，`updated: false`；已关闭未合入 PR 重新投稿时自动避让残留分支）；若存在同版本 Open PR 且提交者为当前权威维护者，则在不 force-push 的前提下向原分支追加新 commit 完整替换该版本目录（自动清理遗留旧文件）并同步刷新 PR 结构化元数据（返回 `200`，`updated: true`）；
5. **只读隔离自检、Webhook 邮件通知与人工审核合并**：PR 触发只读 `pull_request` 工作流（禁用 `pull_request_target`，执行环境零 GitHub 写权限、零 SMTP/发布密钥，自检容器全程 `--network=none`，并通过 `--base-ref origin/main` 仅对新增或非纯 `delisted` 修改的第三方制品校验 `status: active`）；GitHub Webhook（独立 `GITHUB_WEBHOOK_SECRET` 验签）回调网关 `POST /v1/webhooks/github`，过滤非投稿 PR、已关闭 PR 及旧 `head_sha` 失败后，经同一 SMTP 向当前维护者发送三类通知（CI 失败精简诊断与同版本重提指引、PR 合入通知、PR 关闭拒绝与审核意见摘要）。人工审核合并后，由独立受信任发布工作流打包计算 `sha256` 并重生成 `index.json` 与纯静态目录页。**责任边界明确为：投稿网关只负责投稿流程、Webhook 通知与基本入口边界；`pIES-Market` 只负责制品结构、身份与公开契约格式；发布者对公开制品内容与领域正确性负责；第三方代码仅在隔离容器环境内执行。**

## 自包含设备原型库与分层选框规范

1. **同构自包含原型与双形态导入导出**：遵循[设备模型 YAML 与设备原型包](formats/device-model-yaml.md)，支持携带分类元数据（`category` / `tier` / `tags`）、物理端口与方程、默认 `asset_origin`、常值默认与多地区 `regional_economics`（退役 `inputs` 模板、旧单块 `economics` 与包内 `data/*.csv`，严禁内嵌地区税率、折旧制度、精度或可执行路径）。本地上传、离线导入与「我的创作/草稿」同时支持轻量单文件 `.device.yaml` 与完整 `.device.zip` 包。
2. **分层分类与画布快捷选框防杂乱机制**：
   - 成员按 `(user_id, artifact_id)` 独立维护设备库安装状态（`installed`）、**画布选框常驻开关（`in_palette`）**与**星标置顶（`pinned`）**；
   - 新安装的 `tier: generic`（基础通用）原型默认 `in_palette = true`，按 6 大功能大类折叠呈现在建模画布左侧快捷选框中；新安装或从项目画布「另存为设备库原型」沉淀的 `tier: specialized`（专有预制）原型默认收入个人设备库且 `in_palette = false`（可通过「常驻选框」开关随时加入左侧面板，或从建模页底部「+ 从设备库挑选更多…」抽屉按分类/介质/标签即时检索拖入）；
   - 项目画布内对单台节点的参数修改与「高级：端口与方程」解锁微调默认仅保存在该项目节点自身，绝不污染全局设备库；仅显式点击「另存为设备库原型」并通过五步权威校验后才进入设备库。

## 算法插件单向流水线、构建信任边界与运行约束

1. **两阶段单向执行、框架零拷贝交接、极简子进程还原与并联可重试评价**：遵循[算法插件包](formats/algorithm-plugin-package.md)（`plugin.yaml`）与[计算配置](formats/calculation-config.md)，五类插件按职责分属两段单向运行链——数据管理阶段按项目数据集依赖 DAG 拓扑序运行 `data_generator` 产出不可变标准 CSV 版本，计算任务阶段按 `冻结输入 → (generator → solver → backend 极简子进程还原工程解 | algorithm) → [evaluators[]: 0..N 个独立评价器并联执行] → 结果` 单趟单向运行：
   - **单进单出容器与框架硬链接交接**：临时容器仅运行单输入单输出的可插拔计算插件，不承担文件搬运职责；跨环节只读上下文统一由调度框架经硬链接零拷贝组装进目标环节只读 `/work/in`；
   - **项目数据集 DAG 整体拓扑生成与单容器内部迭代**：数据生成器（`data_generator`）在保存配方时通过 `output_contract` 静态推导输出列与单位并做 Kahn 拓扑防环校验，仅经「数据管理」整体异步触发按确定性拓扑序依次执行并单事务原子落盘全部新 `DatasetVersion`（支持单次多列联合输出以保留多序列相关性）；含内部迭代寻优的算法统一在单容器内经 `iteration` 完成；
   - **`backend` 极简子进程还原与并联可重试评价**：分步模式 `solver` 按 0-based 输入原始列序输出原变量解后，由 `backend` 在极简 `spawn` 子进程内流式结合 `variable_map` 忠实还原为业务单位标准工程解（退出即释放内存，不替第三方求解器做重新验算；无可行解时跳过依赖可行解的评价器）；核心求解成功时顶层任务结局仅反映核心求解，下游并联运行 `0..N` 个独立 `evaluator`——局部评价器失败不破坏已封存工程解与其他成功评价块，并支持在结果页单独重试该失败评价器；官方财务评价器复用同源财务规则做全量正向财评，第三方评价器按自描述 `metrics` / `charts` / `tables` 协议由前端通用渲染；插件组合兼容按 `consumes` / `produces` 与生成器/求解器可选 `math_model` 数学能力三层匹配判定。
2. **构建阶段信任边界与单一指定源规则**：
   - 无 `requirements.txt` 的插件强制以 `--network=none` 直接基于本地 `pies-plugin-base` 构建；
   - 含 `requirements.txt` 的插件在 `job_runner` 内存受控上下文中构建，**严禁挂载宿主机业务目录、严禁注入数据库/Redis/密钥等业务凭证，并采用简单超时终止机制（构建在独立执行单元中进行，不深入 Docker SDK 私有对象、底层 socket 或响应流内部建设额外中断逻辑）**；`pip_index_url` 留空走默认公网 PyPI，**非空时仅传 `--index-url <pip_index_url>`**（不拼接 `--extra-index-url`，防多源混合选版与企业内网依赖混淆；上游代理回退由镜像服务端自身负责）；依赖安装失败时后台标记 `build_failed` 并明确弹窗提示具体缺失依赖/插件名称及“请联系管理员安装或配置依赖源”。
3. **安装期断网自检门禁与状态区分**：镜像构建成功后，若 `plugin.yaml` 声明了 `tests`（同时支持单 JSON 简写与 `in/` → `expected/` 完整目录多文件样例），强制经 `job_runner` 在 `--network=none` 容器内全部跑通后才将后台状态由 `building` 置为 `ready`（失败置为 `build_failed`）。**自检通过仅代表通过作者样例与公开契约结构检查，平台不对任何第三方插件的工程最优性或财务正确性背书**。
4. **零私有 SDK 与跨语言纯进程契约**：系统不设独立私有插件 SDK；`backend` 负责将阶段输入扁平标准化至只读 `/work/in`（含 `/work/in/parameters.json`），以工作目录 `/plugin` 直接启动 `plugin.yaml` `runtime.entrypoint` 命令参数数组，并在退出后依据 `contracts/schemas/` 权威校验 `/work/out` 产物。

## 正交运行模式、审批开关与直接卸载

管理员在 `/admin` 维护两项**相互正交**的实例级策略：

| 管理设置 | 控制范围与生效规则 |
|---|---|
| `market_mode`（`local` / `online`） | 控制是否连接远端 `pIES-Market`：本地模式零市场出网请求、隐藏远端条目并禁用外网投稿；联网模式开放远端浏览、下载与邮箱验证投稿 |
| `local_upload_requires_approval`（`true` / `false`） | **在本地模式和联网模式下统一生效**：联网模式下从已审核公共市场直接下载的制品免本地审批；但**任何非管理员成员自行上传或离线导入**的本地制品均受本开关约束（开启时仅做静态结构与契约校验并进入 `pending_approval` 队列、不触发构建，批准后才转入 `building → ready`；关闭时直接进入构建与上架；管理员自身操作免审）。 |

**单步停用与镜像清理**：

- 管理员停用/卸载本地制品时，直接将目录条目标记为 `disabled` 阻止新任务选择，并尽最大努力经 `job_runner` `delete_plugin_image` 清理带 `pies.managed="true"` 标签的 `pies-plugin/*` 镜像（严禁触碰 `pies-plugin-base`；镜像删除失败仅记录告警并清空状态引用，不维护后台重试或阻断状态机）；
- **官方离线套件**包含官方基础设备原型包（`.device.zip`）和核心计算插件，统一维护于 `market/artifacts/ies/`。Docker 构建将制品打包到 `backend` 的 `/app/official-suite/`。首次初始化走标准设备原型导入及插件构建和断网自检流程。新成员默认启用当前已审批且就绪的套件制品（其中 `generic` 原型默认常驻建模画布选框），管理员停用的制品在重启后仍保持停用。
- **已有实例升级制品**可在市场选择新修订或版本，也可在本地模式导入随程序附带的离线套件。先升级 pIES 程序，再导入新设备修订与插件版本。计算配置引用精确插件版本，覆盖升级后应重新选择新版并保存配置。
- 生成器和财务评价器共用的纯数学规则位于 `market/official_shared/`。打包器按 `official_inject.yaml` 注入共享模块，`pies_market.export_official` 将自包含制品导出到独立市场仓库。
- **对象引用保护**：仍被历史项目版本、任务快照或证据引用的对象存储包受引用清单（`object_refs`）保护不得物理删除。

## 外部交付自检清单

- **提交设备原型前**：确认通过 `1.0.0` Schema 与五步入库校验、已声明准确 `category` / `tier`、使用 `regional_economics` 与仅 `constant` 的 `predefined_interfaces`、不含地区税率/精度/代码字段及任何 `data/*.csv` 文件、投稿市场时具备可读 `<publisher>` 前缀、`meta.yaml` 与明确许可证。
- **提交算法插件前**：确认 ZIP 根目录直接放置 `plugin.yaml`（`runtime.entrypoint` 声明合法命令数组，`compatibility` 声明 `pies` 版本范围，`consumes`/`produces` 匹配公开契约），并通过本地上传构建或 `pies_market.check_pr --docker-selftest` 完成 `--network=none` 离线自检；向公共市场投稿时附带清晰 `README.md`、明确许可证与至少一个无网络依赖的 `tests` 样例。
- **经 MCP 辅助开发与入库**：公开契约查询与纯静态校验不改变本地生效目录；正式本地入库独立调用标准导入/上传用例，完整继承上述 `local_upload_requires_approval` 正交审批门禁、单当前生效版本与 `--network=none` 自检规则（详见[MCP 协同适配](mcp.md)）。
