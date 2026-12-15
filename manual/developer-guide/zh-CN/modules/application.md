# 应用用例

> 代码边界：`backend/iesplan/application/`；上位规范：[架构宪法](../ARCHITECTURE_CONSTITUTION.md)

`application` 编排跨模块的完整用户业务动作，持有数据库事务边界与业务级授权检查，同时为 `api`（同步请求）与控制面异步调度（分阶段命令）提供与传输协议无关的公开用例入口。

## 职责与边界

- **拥有**：接收 `ActorContext` 与用例命令；校验业务权限与可选幂等键（仅客户端显式提供时）；协调多个领域公开门面完成业务操作；持有数据库 `commit`/`rollback` 边界；协调对象引用、任务创建与不可变审计日志。
- **不拥有**：设备方程或财务数学计算、底层 ORM 表定义跨模块导出、HTTP Cookie/Response 细节、以及长时计算任务自身的执行状态机。
- **调度分阶段接口（`application.worker`）**：长时任务不能把整个求解过程包裹进单一长数据库事务。`application.worker` 向控制面内嵌调度器暴露任务领取、进度上报、阶段检查点提交及调用计算/结果领域能力的短事务公开命令；文件流式扫描与耗时计算期间不占用数据库连接。

## 用例执行标准模型

```text
接收 ActorContext + Command
  ↓ 加载目标资源并执行后端授权校验
  ↓ 核对生命周期状态与可选幂等键（显式提供时）
  ↓ 调用相关领域模块公开门面（devices / modeling / assembly / finance / storage）
  ↓ 协调持久化、ObjectOwner 引用与脱敏审计
提交数据库事务并返回 ApplicationResult
```

Repository 仅执行 `flush` 或局部 `savepoint`，严禁下层覆盖调用方全局事务；同一用例应可同时被 HTTP 路由与后台任务/CLI 复用。

## 主要用例族

| 用例族 | 职责摘要 |
|---|---|
| `identity` | 用户认证、多会话管理与空闲续期、改密、角色与管理员账号管理 |
| `projects` | 项目创建（含四字段不可变基线 `resolution`/`start_year`/`operation_years`/`scenario_mode`）、轻量克隆、草稿读写、手动固化/恢复版本、归档与删除确认 |
| `datasets` | 源数据/价格 CSV 上传校验（含 `data_raw`）、数据生成器配方保存（静态输出列推导与 Kahn 防环 `DATA-DAG-001`）、引用删除保护（`DATA-DAG-002`）、异步整体拓扑原子生成及项目草稿绑定自动推进 |
| `modeling` | 项目自包含设备节点克隆（Copy-on-Drop）、节点复制、参数与单机方程微调、连接拓扑及显式另存为设备库原型 |
| `planning` / `finance` / `calculation` | 规划配置、财务三件套合并与有效快照引用、计算配置版本化修订管理 |
| `validation` / `tasks` / `results` | 全项目装配校验、快照冻结与任务创建（支持可选幂等键）、结果投影与方案应用 |
| `exports` / `packages` | Excel 报表生成、离线项目包导出与导入提案两阶段确认 |
| `operations` | 系统服务健康聚合、存储容量查看与管理端审计查询 |
| `customizations` | 本地自包含设备原型库（分层分类与成员级选框偏好）/算法插件管理及 pIES Market（本地/联网双模式）生命周期编排 |

## 关键跨模块约束

- **原型克隆与另存入库边界**：拖入设备库原型时在同一项目草稿更新中内联克隆节点完整定义，并对分辨率匹配的包内初始 CSV 自动创建或复用本项目数据集引用（不再分配项目私有 `_N` 模型表）；从画布节点显式执行「另存为设备库原型」时，先经 `devices` 完成五步权威校验，再按标准本地入库流程（继承 `local_upload_requires_approval` 正交审批门禁与单当前生效版本规则）发布至设备库。
- **轻量项目克隆边界（`POST /api/projects/{project_id}/clone`）**：仅限项目所有者调用（包含拥有该项目的管理员；非所有者及非该项目所有者的管理员返回 `403`，未认证 `401`，不存在/已删 `404`；归档项目允许克隆为 `active` 新项目），返回 `201 Created` 与 `{project, my_role}`。支持可选 `name`/`description`（省略 `name` 时由服务端在 200 字符上限内生成唯一默认名，显式重名返回 `409`）。同一事务内直接复制四字段 `project_baseline`、当前草稿（含全部自包含设备节点）、财务/规划/计算配置与所引用的数据集及价格序列版本元数据（含所有数据生成器配方 `generator_recipe` 及其传递引用的上游数据集闭包，按 `reference_paths` 一对一重映射 `generator_recipe.parameters` 与版本 `provenance.generator_generation` 中的 `dataset_id` 及 `upstream_versions`），底层不可变内容与数据对象通过独立 `ObjectRef` 共享 `StoredObject`（不物理拷贝大文件、不绕道 `.zip` 导入导出），默认不复制历史任务、历史项目版本与历史结果证据。
- **计算提交与队列可靠性**：提交用例在事务内完成装配检查、冻结 `CalcSnapshot`、创建 `Task`（显式提供幂等键时去重）与建立快照对象引用；事务提交后再发布队列消息，队列消息丢失时调度器仍可从数据库权威任务表重新发现。
- **跨存储失败可见**：数据库与对象存储操作不伪装为单一跨资源 ACID 事务，也不建设显式操作 ID 幂等重试恢复协议；写入异常时明确报错，由用户重试或后续管理员通过引用清单清理无引用孤儿对象。
