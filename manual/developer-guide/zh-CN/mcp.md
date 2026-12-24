# MCP 协同适配

> 文档状态：生效目标规范；上位规范：[架构宪法](ARCHITECTURE_CONSTITUTION.md)；关联契约：[API 适配](modules/api.md)、[公共契约](contracts.md)、[模型与算法扩展指南](customization-center.md)

本章规定外部 AI 客户端经 Model Context Protocol（MCP）接入 pIES 的协议边界、专用受限凭证、操作权限归属、文件内容交接及协同知识分工。

## 架构定位与同进程无状态传输

MCP 是与前端 HTTP REST 平级的**协议传输适配入口**，位于 `backend/iesplan/api/`，直接调用现有 `application` 层公开用例，复用同一套身份权限、领域校验、事务边界与计算流水线：

```text
Frontend（浏览器会话） ──→ REST 适配入口（/api/*） ──┐
                                                    ├──→ Backend Application 用例 ──→ 领域模块与计算流水线
外部 AI 客户端（Bearer） ─→ MCP 适配入口（/api/mcp） ─┘
```

- **严守薄适配边界**：禁止在 `backend` 内部回环发起 HTTP 请求、禁止复制第二套项目/数据/配置/任务校验逻辑、禁止机械将全部 REST 端点一对一翻成工具、禁止引入独立 MCP 微服务或恢复私有 SDK，亦不在系统内嵌大模型客户端或 Agent 状态机。
- **同进程无状态 Streamable HTTP**：统一通过 `/api/mcp` 提供无状态 JSON-RPC 2.0 请求—响应入口（复用现有反向代理与单控制面部署，不维护跨请求 SSE 会话状态机；JSON-RPC Notification 返回 `202 Accepted` 空体，`GET/DELETE /api/mcp` 返回 `405 Method Not Allowed` 声明纯无状态模式）。
- **客户端接入范围**：面向支持配置 Streamable HTTP 地址与自定义 `Authorization: Bearer <token>` 请求头的标准 MCP 客户端；当前采用轻量化命名凭证，暂不内置 OAuth 授权服务器，不承诺兼容强制要求动态 OAuth 握手的客户端。
- **结构化诊断映射与三类诊断分流**：协议与 Schema 结构错误返回 JSON-RPC 标准错误码（入参结构/类型/枚举非法统一返回 `-32602`）；领域与用例异常（`AppError` / `DataValidationError` 等）映射为带标准错误码、字段定位与诊断列表的结构化工具错误结果（`isError: true`），严禁泄露堆栈、SQL、宿主机路径或原始 `str(exc)` 回退文本（未捕获内部异常统一映射 `API-500-001` / `ies.error.internal`）。领域模块与 HTTP REST 保持原有 8 字段标准错误信封与无文案 `Diagnostic` 不变；`/api/mcp` 按三类诊断分别处理：对标准 `Diagnostic`（工具错误及带 `message_key` 的校验/上传诊断）在传输输出边界消费仓内单源诊断文案目录附加可读 `message` 与 `fix_hint`（制品静态校验返回 `valid: false` 时若含 `{code, message, params}` 无 `message_key` 业务校验记录，则保留该已策划公开 `message` 与 `valid: false` 语义、附 `fix_hint` 而不覆写）；任务运行日志（`get_task_detail`）统一消费公开投影（保留既有字段形状并令 `stack_trace` 恒为 `null`、`context` 仅保留脱敏公开字段，对历史或容器 `stderr` 夹带的 Python 源码帧片段与内部模块路径前缀执行脱敏清理，保留工程错误说明）；制品构建/自检诊断原样保持公开投影。

## 专用受限凭证与两层权限模型

MCP 凭证不等同于长效浏览器窗口会话，采用用途受限的独立凭证，有效权限满足交集收敛关系：

```text
P_MCP = P_user ∩ P_token
```

即 MCP 永不产生超越所属用户的新权限，仅在用户既有角色与项目 `view`/`edit` 权限基础上按凭证能力进一步收窄。由于管理员账号天然兼具完整工程师项目持有能力，本地单账号使用者仅需在管理员账号下签发 **1 枚** MCP 凭证即可完成本人项目建模、数据导入、计算调度与制品入库，同时下表禁止项（项目删除、`/admin` 系统治理与审批、密码与凭证管理）在服务端对管理员 MCP 凭证同样硬性阻断：

| 凭证属性 | 规范语义 |
|---|---|
| 所属用户 | 绑定签发账号，继承其角色、项目成员权限与制品命名空间 |
| 凭证名称 | 标识具体 AI 客户端或工作流用途 |
| 凭证哈希 | 服务端仅持久化单向哈希，明文仅在签发响应展示一次 |
| 计算与方案决策授权 | 布尔开关（默认关闭），控制计算任务调度与结果方案选定操作 |
| 签发时间与有效期 | 记录签发 UTC 时间与可选到期时间，支持到期自动失效 |
| 撤销状态 | 支持单条独立撤销；账号停用或密码/凭证版本轮换时统一失效 |

- **双向凭证用途隔离**：`/api/mcp` 仅接受 `Authorization: Bearer <mcp_token>`，拒绝浏览器会话 Cookie；常规 `/api/*` REST 路由一律拒绝 MCP 凭证，防止持 MCP 凭证直接调用常规 REST 端点绕过工具范围限制。
- **撤销与在途任务边界**：凭证撤销、过期或账号停用后立即拒绝后续 `/api/mcp` 请求（日常鉴权保持只读，不因高频读取反复写库刷新使用时间戳）；此前已合法提交并冻结快照的计算任务按既有任务生命周期继续执行，不因凭证事后撤销而联动取消。

## 操作范围与用例归属

MCP 必须保障“发现 → 数据导入 → 模型与配置草稿编制 → 保存版本与配置 → 全项目校验 →（获授权后）计算与结果闭环”链路完整不断档，具体归属如下：

| 业务操作范围 | 默认凭证 | 开启计算授权凭证 |
|---|---|---|
| 查询平台工程语义、公开契约 Schema、草稿命令 Schema、帮助文档与地区 `FinanceProfile` | 允许 | 允许 |
| 查询设备库原型（分类/分层/端口/默认经济/自带序列）、可用阶段插件与 `parameters_schema` | 允许 | 允许 |
| 查询项目列表、详情、版本历史、任务状态与已封存结果/窗口步序列 | 允许 | 允许 |
| 新建项目（含四字段不可变基线 `resolution`/`start_year`/`operation_years`/`scenario_mode`）、轻量克隆项目（`clone`）、归档与取消归档（`archive`/`unarchive`） | 允许 | 允许 |
| 创建数据集、上传标准无 `# device_id` 的 `step` CSV（含 `data_raw` 与 `conversion_note`）、配置数据生成器配方（`generator_recipe`）、触发项目数据集整体拓扑生成、查询量纲概览与代表窗口 | 允许 | 允许 |
| 编辑画布拓扑与自包含设备节点草稿（Copy-on-Drop 克隆、内联方程微调、另存入库）、财务/规划/计算配置，保存项目版本 | 允许 | 允许 |
| 执行全项目装配与配置校验诊断 | 允许 | 允许 |
| 基于已完成规划解回填参数派生新项目版本与草稿（`apply-result`） | 允许 | 允许 |
| 设备原型（`.device.yaml` / `.device.zip`）与算法插件包静态契约校验、本地生态标准入库、自检诊断查询及已审就绪制品成员安装启用/选框偏好设置 | 允许 | 允许 |
| 提交正式计算任务（`calc`/`optimization`）、取消任务（`cancel`）、重试失败任务（`retry`） | 禁止 | 允许 |
| 单项失败评价器重试（`evaluators/retry`） | 禁止 | 允许 |
| 标记结果采纳或参考基准方案（`select`：`adopt`/`reference`） | 禁止 | 允许 |
| 删除项目（`delete`） | 禁止 | 禁止 |
| 实例管理、用户管理、生态开关配置与待审制品审批（`/admin`） | 禁止 | 禁止 |
| 账号密码修改及签发、修改或撤销任何 MCP 凭证 | 禁止 | 禁止 |

上表中标为两者均“禁止”的操作不向 MCP 开放，且因 MCP 凭证不可用于常规 REST 接口而形成服务端硬隔离；获授权凭证提交计算任务或记录方案选定时，完整遵守[公共契约](contracts.md#快照与异步契约)的必填 `evaluation` 输入与冻结规则，并在持久化记录中标明 MCP 凭证渠道来源。

## 文件内容交接与电子表格导出边界

外部 AI 在客户端本地清洗生成的 CSV、编写的 `.device.yaml` 或插件源码位于客户端文件系统，不在 `backend` 容器内：

- **纯载荷传输（禁读服务端路径）**：MCP 工具仅通过请求参数接收 UTF-8 文本、结构化文件树映射或 Base64 编码字节流，并严格复用既有上传体积与归档解压上限；**严禁提供按客户端传入路径直接读取或写入服务端/宿主机文件系统的参数**，亦不单建平行文件同步服务。
- **渐进式信息披露与窗口读取**：高频大返回发现与读取工具（`get_platform_semantics`、`list_enabled_devices`、`list_available_plugins`、`get_project`、`get_task_result`）统一采用**默认摘要、按需展开**契约，通过 `detail`（`summary` / `full`）、`sections`、`financial_sections` 或单项筛选参数控制上下文预算；大型数据集序列与求解步序列继续通过量纲统计概览、代表窗口及 `[start, end)` 分页切片读取，避免默认调用将海量元数据或全周期明细塞入上下文。
- **数据校验与防公式执行分工**：标准 CSV 数值列（含负电价、负温度、双向能流负值等合法工程负值）按既有数值契约严格解析；`conversion_note` 来源转换说明、项目/设备名称等自由文本按字段长度与类型规则原样保存，不做启发式全局字符扫描拦截；电子表格（`.xlsx`）导出边界统一将所有用户与评价器文本按纯文本单元格写入，确保表格软件打开时不作为公式求值执行。

## 制品开发校验与审批继承

通过 MCP 辅助开发设备模型与算法插件时，严格区分两类独立工具：

1. **纯静态校验工具**：校验 `.device.yaml` / `.device.zip` 原型包或插件 `plugin.yaml`/归档布局及公开契约匹配性，返回结构化诊断，**不写入数据库、不改变实例当前生效制品**；
2. **本地目录正式入库工具**：直接复用[模型与算法扩展指南](customization-center.md#正交运行模式审批开关与直接卸载)定义的标准导入/上传用例，完整继承 `local_upload_requires_approval` 正交审批开关与单当前生效版本规则——开启本地审批时，非管理员经 MCP 提交仅做静态校验并进入 `pending_approval` 待审队列（不直接触发镜像构建）；无需审批或管理员提交时正常执行受控构建与 `--network=none` 离线自检；同版本已就绪冲突返回 `409`（`build_failed` 状态允许同版本重传修复），不单设绕过审批或单版本规则的平行临时沙箱目录。

## 面向外部 Agent 的信息架构与交互契约

为确保未阅读源码、未预装专用 Skill 的通用外部 Agent 也能以低认知成本、低上下文消耗自主完成建模、纠错与结果分析，`/api/mcp` 遵守以下协议与交互契约：

### 首次接入引导与导航资源

- **操作指南型 `initialize.instructions`**：握手响应的 `instructions` 必须以简明、面向操作的方式声明核心概念关系（Project / Device Prototype / Device Instance / Dataset / Project Version / CalcSnapshot / Task）、按用户意图分流的推荐入口、逻辑工具域导航、当前已认证凭证的计算授权范围（复用 `allow_task_submission` 事实）以及写前与提交计算前准则，不得仅提供笼统的功能简介。
- **只读导航 Resources 与模板声明**：在保留 `pies://semantics/platform` 与 `pies://contracts/<filename>` 权威契约资源的基础上，提供面向任务的轻量导航资源 `pies://guide/start`、`pies://guide/concepts`、`pies://guide/modeling`、`pies://guide/results` 与 `pies://guide/extensions`（仅负责概念图、工具域地图与权威文档/契约引用，禁止复制工程公式、税制或 CSV 细则），并通过 `resources/templates/list` 显式暴露 `pies://manual/{locale}/{doc_id}` 资源模板。

### 参数自描述、草稿命令发现与错误通道分流

- **固定结构内联 `inputSchema`**：结构固定且紧凑的入参对象必须在 `tools/list` 的 JSON Schema 中按权威业务解析器精确声明：
  - `set_project_finance_profile.profile_ref` 声明 `required: ["id"]`、`additionalProperties: false` 且 `id` 为业务字符串 `profile_id`（非数据库行整数 ID）；
  - `create_dataset` / `update_dataset_generator_recipe` 的 `generator_recipe` 声明 `required: ["plugin_ref"]`、`additionalProperties: false` 及 `parameters`、`seed`；
  - `submit_task.evaluation` 声明 `evaluation_years`、`construction_period`、可选 `operation_years`（缺省时由 `project_baseline.operation_years` 推导；显式传入须与基线一致）、`discount_rate`（`0..1`）、`construction_payments`（项内 `t` 为非负整数、`ratio` 仅为 `0..1` JSON number）及可选 `comparison`（经 `oneOf` 严格区分 `absolute` / `reference` / `difference` 三种模式与 `task_result` / `declared` 基准结构，其中 `difference` 模式下 `declared.annual_net_flows` 明确为十进制定点金额字符串数组）；跨字段业务关系（年限相加、比例精确求和等于 1、运营年限匹配基线与长度 `E+1`）继续由权威任务解析器以 `TASK-REQ-015` 校验，基准查询按现行语义区分错误码（基准任务不存在 `RES-MISS-003`、无权访问基准项目 `PERM-DENIED-001`、证据不匹配/未完成/缺少有效财务评价 `TASK-REQ-015`），不在 `api/mcp.py` 重复实现；
  - 四类配置文档工具按各自真实结构分别声明（均设 `additionalProperties: false`）：`register_finance_profile` 声明全部 8 个必填顶层字段（`schema`、`schema_version`、`profile` 含 `id`/`region`/`currency`/`base_year`/`price_basis`、`credit_pools`、`tax_categories`、`surtaxes`、`income_tax`、`net_cashflows`）及 4 个可选顶层字段（`default_tax_categories`、`amounts`、`cash_movements`、`assets`）；`save_project_finance_overrides` 声明 3 个必填顶层字段（`schema`、`schema_version`、`profile_ref: {id: string}` 严禁额外字段）及 9 个可选顶层字段（`default_tax_categories`、`credit_pools`、`tax_categories`、`surtaxes`、`income_tax`、`net_cashflows`、`amounts`、`cash_movements`、`assets`）；`save_project_calculation_config` 声明 12 个必需顶层键并指向 `calculation-config-1.0.0.schema.json`；`save_project_planning_config` 仅声明 `objective`（`sense`、`expression`）、`variables`（必填，项内声明 `device_ref`、`parameter` 及可空可选 `lower_bound`、`upper_bound`、`unit`）与可选 `constraints`、`construction_units`（禁止附加 `schema`/`schema_version` 文档头）；项目创建与内置模板工具同步提供 `create_project(region?, finance_template_id?)`、`list_finance_templates(region?)` 与 `apply_finance_template(project_id, template_id)`（平台不设汇率换算工具）；
  - `update_project_draft` 声明全部 5 个 `unit` 与 12 种 `type` 枚举；`model.clone_prototype` 仅接受稳定标识 `prototype_id`，且种子 CSV 先按自身分辨率导入、仅分辨率匹配项目基线时自动绑定（否则保留槽位未绑定并返回 `unbound_notices`）；`model.upsert_device` 与设备装配节点统一仅接受和读取规范字段 `asset_origin`（全面退役旧别名 `kind`，不留历史草稿读取兼容分支）。
- **复杂草稿命令按需发现**：`update_project_draft` 的 12 种语义命令不平铺塞满 `tools/list`；由 `application/projects` 维护单一权威命令规格表（同步派生发现目录与 MCP 命令枚举），经只读工具 `get_draft_command_schema(command_type?)` 按需返回命令索引或单条命令的 `payload_schema`、`required_fields`（`string[]`）、`field_sources`、`update_semantics`、`minimal_example`（完整 `{unit, type, payload}`）与 `related_tools`。
- **协议错误与业务工具错误分流**：`tools/call` 在进入业务用例前执行 Draft 2020-12 `inputSchema` 校验。非法 `domain` / `detail` / `sections` / `financial_sections` 枚举、互斥选择器冲突、非字符串 `profile_ref.id`、配置文档缺少必填或含未知顶层字段、`evaluation` 缺必填字段/含未知字段/金额数组元素类型错误、未登记草稿命令 `type` 等结构错误统一返回 JSON-RPC `-32602`（含 `error.data.errors[].path` 与 `message`）；合法结构进入用例后的业务校验失败（`unit` 与 `type` 前缀不匹配 `PROJ-CMD-002`、草稿命令业务负载错误 `PROJ-CMD-005`、财务领域校验 `PROJ-FIN-*`、评价关系或基准证据冲突 `TASK-REQ-015`、计算未授权或基准越权 `PERM-DENIED-001`、对象或基准任务不存在 `RES-MISS-003`）统一返回工具错误 `isError: true`。

### 渐进式信息披露与统一选择器契约

高频大返回读取工具统一采用**默认摘要、按需展开**契约，并遵循一致的选择器规则：

- **统一选择器规则**：省略选择器时返回默认摘要；显式指定局部选择器（`sections`、`financial_sections`、`device_name`、`field`、`plugin_ref`）时仅返回请求内容与必要身份字段；`detail` 与互斥局部选择器同时传入、或同一请求内出现相互矛盾的选择器（如同时请求 `draft_summary` 与 `draft_full`，或同时在 `sections` 中传 `financial_evaluation` 又传 `financial_sections`）统一返回 JSON-RPC `-32602`；`sections` 与 `financial_sections` 必须为非空、元素唯一、严格受控枚举的数组；合法选择器命不中业务对象（如不存在的 `device_name`、`plugin_ref`、`field`）返回领域 `NotFoundError`（`RES-MISS-003`），空集合（`[]`）与对象缺失（`null` / `404`）严格区分。

| 工具 | 默认摘要内容（`detail="summary"`） | 按需展开与边界语义 |
|---|---|---|
| `get_platform_semantics` | 无 `domain` 时返回 `{schema, schema_version, detail: "summary", domains: {<domain>: {field_count, fields: [{key, label}]}}}` | 指定 `domain`（默认 `detail="full"`，传 `detail="summary"` 仅含 `label`/`description`）；传 `field` 时必须同时传 `domain` 且不得与 `detail` 并传，返回单字段 `{schema, schema_version, domain, field, definition}`；无参 `detail="full"` 保留 `{detail: "full", semantics}` |
| `list_enabled_devices` | 保留既有全部 8 项筛选参数，返回筛选后 `{count, detail: "summary", devices: [...]}`（精简卡片含 `id`、`stable_id`、`version`、`ref`、名称、分类/分层/标签、`asset_origin`、载体、端口摘要、`key_property_names`、`has_economics`、`seed_dataset_count`、选框状态，剔除 README/Changelog 与完整元数据） | 传 `detail="full"` 返回完整目录元数据；单设备完整物理/方程/经济规格调 `get_local_artifact(artifact_id, detail="full")` |
| `list_available_plugins` | 返回 5 桶结构（`data_generators` / `generators` / `solvers` / `evaluators` / `algorithms`，指定 `kind` 时仅填充目标桶、其余为空 `[]`），每项含 `ref`、`stable_id`、`version`、`consumes`、`produces`、`parameter_names`，以及按插件声明附带的可选字段（`data_generators` 含双语 `name`，各类插件按声明附带 `capabilities`、`modes`、`precisions`、`outputs`、`indicators`、`factor_presets`、`parameter_presets`），省略长 `description`、`parameters_schema` 与适用插件（`data_generator`）的 `output_contract` | 传 `detail="full"` 展开完整参数 Schema（含 `unit`、`project_reference`、`factor_reference`、`data_reference` 标注）与适用输出契约；传 `plugin_ref`（可配合 `kind`）直接返回单插件完整 `{kind, plugin}`（不得与 `detail="summary"` 同传，未命中返回 `RES-MISS-003`） |
| `get_project` | 由单一 `application` 读用例聚合返回 `{detail: "summary", project, my_role, draft: {..., device_count, connection_count, has_system_equations, devices_summary, connections}, configs_status, versions_summary}`；`devices_summary[]` 必须复用装配公开投影提供规划引用 `ref`（`name` 用于草稿命令与连接，`ref` 用于规划变量与装配引用，`source_prototype` 对手工节点为 `null`）；`configs_status` 固定 5 字段：`finance_profile_id`（`string \| null`，业务 `profile_id` 字符串而非 DB 行 ID）、`finance_overrides_revision`（`integer \| null`，清空覆盖追加新空修订非 `null`）、`effective_finance_revision`（`integer \| null`）、`planning_config_revision`（`integer \| null`，保存财务覆盖或切换 Profile 使原规划失效时为 `null`）、`calculation_config_revision`（`integer \| null`，最新计算配置 `version`；恢复历史版本后均读当前指针）；`versions_summary` 为 `{total, latest \| null}` | `detail`、`sections`（枚举 `project` / `draft_summary` / `draft_full` / `configs_status` / `versions`）、`device_name` 三类选择器互不混用；`device_name` 返回单台完整自包含节点（含 `ref`）；`detail="full"` 返回完整草稿、版本历史与 `configs_status`；独立 `get_project_*` 工具未配置时保持原有 `404` |
| `get_task_result` | 返回任务与证据状态、`solver_summary`、冻结规划目标 `planning_objective`（`{sense, expression} \| null`，取自快照规范装配而不回读草稿）、`metrics_summary`、`planning_solution`、权威 `financial_absence`、紧凑 `financial_summary`（缺失 `financial_evaluation` 时为 `null`；存在时保留原封存精度，含 `status`、`perspective`、`perspective_description`、`currency`、`price_basis`、`base_year`、`profile_id`、`evaluation_years`、`construction_period`、`operation_years`、`discount_rate`、`construction_total`、`construction_total_unit`、`annual_fixed_om`、`npv`、`npv_unit`、`irr`、`irr_status`、`static_payback`、`static_payback_unit`、`static_status`、`dynamic_payback`、`dynamic_payback_unit`、`dynamic_status`、`comparison_mode` 与 `available_financial_sections`，其中 `perspective_description` 与两项回收期单位在原块缺席时固定输出 `null`）、`evaluator_results`、`evaluation_reports_catalog`（空时 `[]`，非空项固定为 `{evaluator, title, summary, metrics_count, charts_count, tables_count}`，`summary` 缺席为 `null`）、`hourly_refs_summary`（缺失时 `null`）与项目级 `selection`（注意 `selection` 为项目当前选定记录，不必然归属当前查询任务） | `detail="full"` 展开完整封存结果；`sections`（枚举 `solver_summary` / `metrics_summary` / `planning_solution` / `financial_summary` / `financial_evaluation` / `evaluator_results` / `evaluation_reports` / `hourly_refs` / `selection` / `snapshot_refs`）与 `financial_sections`（15 项精确枚举：`evaluation`、`comparison`、`annual_net_flows`、`annual_operation`、`cost_items`、`monthly_demand`、`monthly_tiered_bills`、`tax_cash`、`salvage_recoveries`、`payments_applied`、`assets`、`cash_movements`、`amounts`、`net_cashflows`、`construction_units`，与 `available_financial_sections` 严格一致）可独立或组合按需拉取，不可与 `detail` 同传；无 `financial_evaluation` 时请求 `financial_sections` 返回 `financial_sections: null` 并附 `financial_absence`，不伪造空明细 |
| `get_local_artifact` | 默认返回制品状态、成员安装/选框态、构建/自检诊断及对应精简规格摘要（`device_model` 附 `device_summary`，插件类型附 `plugin_summary: {capabilities?, modes?, precisions?, outputs?, indicators?, factor_presets?, parameter_presets?, consumes, produces, parameter_names}`；不返回冗长 `docs`、媒体列表与完整 `metadata`） | `detail="full"` 返回制品状态与完整技术 `specs`（设备物理/方程/经济/种子或插件参数 Schema 与适用 `output_contract`），避免 `metadata`/`docs`/`specs` 重复堆叠 |

### 单源诊断渲染与自我纠正边界

- **清晰所有权分工**：
  - 诊断码、严重度、位置与插值参数由各领域/应用模块拥有；
  - 诊断码 ↔ `message_key` / `fix_hint_key` 映射由既有 `core/diagnostics.py` 与 `assembly/diags.py` 维持（严禁导入期副作用改写或新建第二套映射表）；
  - 跨前端 UI 与 `/api/mcp` 的诊断/错误文案统一收敛至仓内单一文件 `contracts/diagnostics/messages-1.0.0.json`（含 `zh-CN`、`en-US` 与可选面向 MCP 的 `agent` 修复提示），前端仅在构建上下文按需复制该目录并在薄封装中映射 `zh`/`en`，页面级 UI 标签保留在前端页面字典。
- **参数与渲染契约**：标准领域 `Diagnostic` 继续保持无文案原则（仅输出 `message_key` 与结构化 `params`，不硬编码人类文案）；字符串字段 `params.detail` 仅用于确需公开可读原因的应用请求/输入校验异常（如草稿命令与配置引用校验，结构化辅助清单如 `missing`、`extra`、`allowed` 置于 `params` 同级键，并由异常源显式赋值精确 `location.field`、专用 `message_key` 与 `fix_hint_key`）。插值仅替换 `{identifier}` 形态占位符，把 `agent` 提示中的 JSON 对象花括号视作字面文本，且模板缺少必需插值参数时禁止向客户端输出未解析占位符（须回退到公开 `params.detail` 或无占位符兜底文案）；`/api/mcp` 对标准 `Diagnostic` 与工具错误输出保留原结构字段，并固定附加非空字符串 `message` 与字符串 `fix_hint`（无可执行建议时固定为 `""`）。

### 意图驱动的内置 Prompts 与工具属性标注

- **8 个分流清晰的内置 Prompt**：提供 `inspect_project`、`model_energy_project`、`clean_excel_to_dataset`、`configure_planning`、`review_before_submission`、`analyze_task_results`、`author_device_model` 与 `author_algorithm_plugin`。所有 Prompt 严格校验参数类型、枚举与未声明参数（非法值、显式 `null`/空串枚举、布尔/浮点 ID、互斥组合如 `goal="create"` 与 `project_id` 并传均返回 JSON-RPC `-32602` 并附结构化 `error.data.errors[].path` 与 `message`，禁止静默回退）；`project_id`/`task_id` 接受正整数或十进制正整数字符串；`model_energy_project` 按新建/修改/优化与计算授权明确分流；`clean_excel_to_dataset` 按 `device`/`price` 彻底分流。
- **全量工具 `annotations` 与克制 `outputSchema`**：`tools/list` 为全部工具声明标准 MCP `annotations`（`readOnlyHint`、`destructiveHint`、`idempotentHint`、`openWorldHint`），准确反映修订追加（如 `clear_project_finance_overrides` 非幂等）、覆写/规划失效（如 `update_dataset_generator_recipe`、`save_project_finance_overrides`、`select_task_result` 为破坏性）与受控镜像构建联网拉依赖（`import_plugin_package` 的 `openWorldHint: true`）。`allow_task_submission` 授权边界继续唯一由 `_ToolSpec.requires_task_submission` 派生工具描述与服务端强制鉴权（不依赖四项标准布尔标注单独表达）；`outputSchema` 仅为高频衔接核心工具提供精简声明，避免撑大 `tools/list`。

## 协同知识交付边界（Skill 与 Prompts）

为帮助外部 AI 准确理解综合能源系统工程建模顺序而不产生多源规范漂移，各层职责固定如下：

| 知识类别 | 唯一权威来源 |
|---|---|
| 文件格式、字段结构、单位与取值约束 | `contracts/schemas/` 与公开格式契约 |
| 诊断消息与修复提示文案 | `contracts/diagnostics/messages-1.0.0.json`（前端 i18n 与 `/api/mcp` 共用） |
| 平台、设备与插件双层工程语义 | `GET /api/deployment/semantics`、制品自身声明及对应 MCP 发现工具 |
| 草稿语义命令与工具输入输出结构 | `application/projects` 命令规格、`/api/mcp` 工具 Schema 与 `get_draft_command_schema` |
| 常见协同任务的交互启动提示与概念导航 | `/api/mcp` 内置 MCP Prompts、只读导航 Resources（`pies://guide/*`）与契约 Resources |
| 工程建模顺序、非标 Excel 清洗方法与扩展编写案例 | 随产品静态分发的可下载官方 Skill 包 |

官方 Skill 包仅承载操作方法论、工作流顺序检查表与典型工程示例，**禁止在 Skill 内手工复制完整的 JSON Schema、参数大字典、独立校验脚本或私有 API 客户端代码**。Skill 属于可选操作知识而非运行依赖；不支持 Skill 的客户端同样仅凭 `/api/mcp` 工具、内置 Prompts/Resources 与公开文档即可完成全部协同闭环。
