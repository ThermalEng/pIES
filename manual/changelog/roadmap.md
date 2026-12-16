# Roadmap

Roadmap 记录尚未交付的功能规划、版本顺序与退出标准。已通过验收并合入主线的功能统一记入[更新日志](README.md)并从本页移除。

## 版本规划约定

- `0.x`：正式发布前的契约收敛、工程验收与发布准备；
- `1.0.0`：小范围测试发布版本；
- `1.x`：测试期间的功能扩展与迭代（2.0 正式发布前自有契约标记固定为 `1.0.0`）；
- `2.0.0`：首个面向公众发布的版本（发布前制定兼容与迁移规则）。

## `1.10.0` 已交付基线

```text
第三方攻击面与公共边界（0.2–0.4）
  → 输入与装配契约（0.5–0.7）
  → 生成—执行—结果（0.8–0.10）
  → 应用编排与追溯切换（0.11–0.12）
  → GUI 与前端收敛（0.13–0.14）
  → 财务与预测计算收敛（0.14.5）
  → 全流程工程测试、正式打包与版本发布（1.0.0）
  → 求解器内建结构加速与大规模长周期求解优化（1.1.0）
  → 临时计算容器流水线、统一插件契约与后端资源调度收敛（1.1.5）
  → 单向计算流水线、受限子进程还原与并联评价底座（1.1.6 / F1–F4 & G0）
  → 开放模型与算法插件生态、pIES Market、参考件与适度防御架构收口（1.2.0 / E1–E5b & ADR-0018）
  → 插件与设备平权、离线基础套件、项目克隆和示范包（1.3.0）
  → 工程语义、标准 step 数据集与量纲画像（1.4.0）
  → MCP 开放协同工作流、专用隔离凭证、制品开发与官方方法论 Skill（1.5.0）
  → 前端视觉设计体系、双主题重塑与全站交互体验升级（1.6.0）
  → 全流程工程案例回归、稳定性修复与长周期 MILP 结构加速（1.7.0）
  → 设备内聚经济建模与地区通用财税配置重构（1.8.0 / ADR-0019）
  → 自包含设备原型契约、Copy-on-Drop 节点与分层设备库管理（1.9.0 / ADR-0020）
  → 数据生成器、项目基线运营年限上移与数据集依赖 DAG 拓扑生成（1.10.0 / ADR-0021）
```

*(注：`0.2.0`～`1.10.0` 的变更记录详见[更新日志](README.md)。)*

## `1.11.0` — MCP 面向外部 Agent 的信息架构、渐进式披露与自纠正升级

在保持数据库表结构、HTTP REST 8 字段错误信封、领域层无文案边界与 MCP 凭证权限隔离不变的前提下（按宪法 `1.28.1` 第 2.2 节与第 18 节的 `2.0` 前 `1.x.0` 单一当前契约演进规则），将 `/api/mcp` 从“功能可用”升级为面向无背景通用外部 Agent 的高可用协同产品：

- **接入引导、精确参数契约与渐进式披露（`S1`）**：将 `initialize.instructions` 升级为包含核心概念关系、当前凭证计算授权范围、意图入口与写前准则的紧凑操作指南（随切片增量演进）；按权威解析器精确补齐 `profile_ref`、`generator_recipe`、`evaluation`（含 `absolute`/`reference`/`difference` 比较与纯 JSON number 付款比例）、四类配置工具（`PlanningConfig` 不设文档头）及草稿命令枚举的 `inputSchema`，新增基于 `application/projects` 单源规格的只读工具 `get_draft_command_schema`（覆盖全部 14 种草稿命令并退役 `model.upsert_device.kind` 别名）；为 `get_platform_semantics`、`list_enabled_devices`、`list_available_plugins`、`get_project`、`get_task_result`、`get_local_artifact` 全面切换**默认摘要、按需展开**与统一选择器契约（`get_project` 摘要经单一应用读用例提供规划 `ref` 与 `configs_status`），并同步受影响 MCP E2E 断言；
- **单源诊断渲染、任务日志公开投影、Prompts 重构与工具标注（`S2`）**：建立仓内单源诊断文案目录 `contracts/diagnostics/messages-1.0.0.json` 供前端 i18n（仅复制 `contracts/diagnostics/`）与 `/api/mcp` 共同消费，修复草稿与配置引用应用校验漏传字符串 `params.detail` / 粗粒度 `location` 的缺陷；严格分流标准 `Diagnostic`（含制品静态校验 `valid: false` 公开失败记录）、任务运行日志（保留公开投影字段形状且 `stack_trace` 恒为 `null`、`context` 脱敏）与制品构建诊断，禁止 `str(exc)` 回退；收紧全部 Prompt 参数校验，拆分 `author_device_model` / `author_algorithm_plugin`（移除旧合并名 `author_device_or_plugin`）并补齐共 8 个意图清晰的内置 Prompt；为全部 59 个工具声明准确的 MCP `annotations`；
- **概念导航资源、精简输出契约与无 Skill 盲测验收（`S3`）**：新增只读导航资源 `pies://guide/{start,concepts,modeling,results,extensions}` 并经 `resources/templates/list` 暴露 `pies://manual/{locale}/{doc_id}`；为高频衔接核心工具补充精简 `outputSchema`；同步官方 Skill 包与中英文文档。

**退出标准**：后端、前端单源诊断目录、官方 Skill 与双语文档完整对齐，通过 Docker 后端/前端逻辑/E2E 回归（保留 REST 8 字段与跨用例导入既有门禁）以及**无 Skill、不阅读源码的外部通用 Agent 盲测验收**（零字段猜测完成发现、建模、纠错与结果解读，默认调用在固定官方套件夹具下满足紧凑 JSON 上下文预算基线）。

## `2.0.0`

首个面向公众发布的版本。

- 冻结公开契约边界，制定正式版本兼容与数据升级迁移政策；
- 提供单机部署一键一致性备份、恢复与回滚工具。

**退出标准**：公开契约与兼容迁移政策完成冻结；部署、升级、备份、恢复与回滚经真实环境验收；官方基础套件、示范项目与中英文文档同实际行为完全一致。
