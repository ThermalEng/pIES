# Roadmap

Roadmap 记录尚未交付的功能规划、版本顺序与退出标准。已通过验收并合入主线的功能统一记入[更新日志](README.md)并从本页移除。

## 版本规划约定

- `0.x`：正式发布前的契约收敛、工程验收与发布准备；
- `1.0.0`：小范围测试发布版本；
- `1.x`：测试期间的功能扩展与迭代（已完成至 `1.12.0`）；
- `2.0.0`：首个面向公众发布的正式版本（公开契约冻结于 `1.0.0` 稳定基线，正式兼容与迁移政策见 [兼容与迁移政策](../developer-guide/zh-CN/compatibility-and-migration.md)）。

## `2.0.0` 已交付基线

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
  → MCP 面向外部 Agent 的信息架构、渐进式披露与自纠正升级（1.11.0 / S1–S3）
  → 评价器自声明指标目录、插件内建参考因子预设与计算配置实体/因子绑定（1.12.0 / ADR-0022）
  → 单机一致性运维工具、向前迁移护栏、公开契约冻结与正式兼容迁移政策（2.0.0 / ADR-0023）
```

*(注：`0.2.0`～`2.0.0` 的变更记录详见[更新日志](README.md)。)*

## `2.1.0` 规划：预构建 Docker 镜像双体系分发与应用内自动升级

按 [部署与运行（`1.3.0`）](../developer-guide/zh-CN/deployment.md) 分三个切片交付，完成后转入更新日志：

1. **切片 1：镜像分层瘦身与四仓多架构发版流水线**
   - `backend/Dockerfile` 拆分 `runtime`/`test` 目标并移除依赖层 `pip --upgrade pip`，按变更频率重排 4 个镜像分层并锁定共享 `python:3.12-slim` 底座，为 `pies-backend` 写入标准 OCI 版本元数据标签；
   - 新增纯镜像编排 `deploy/docker-compose.release.yml` 与 GitHub Actions 流水线（`release-images.yml`、`sync-base-images.yml`），实现 `v*` Tag 触发的原生 `amd64`/`arm64` 构建、GHCR 冷启动冒烟验收与 `skopeo` 无损同步至腾讯云 TCR（国内主）、阿里云 ACR（国内备）及 Docker Hub（国外备）。
2. **切片 2：双体系一键镜像安装与无 Git 运维升级**
   - 升级 `scripts/install.sh` / `scripts/install.ps1` 默认采用预构建镜像分发（国内 TCR→ACR→GHCR、国际 GHCR→Docker Hub 自动探测回退，拉取 `:latest` 后按 OCI Label 自动锁定 `PIES_VERSION`），保留源码构建模式；
   - 升级 `scripts/pies-ops.sh` / `scripts/pies-ops.ps1` 支持无 Git 依赖的镜像模式“先预拉、再停写备份切换与自动回滚”，并同步更新中英文根 `README`。
3. **切片 3：OCI 版本检测、前端新版本告警与设置页一键自动升级**
   - 后端新增管理员专用 `/api/admin/system/update-status` 与升级编排接口，直查当前 Docker 仓库 `pies-backend:latest` OCI Labels（低频缓存、断网静默容错）；
   - `job_runner` 扩展受控 `/v1/system/upgrade` 契约，复用 `pies-job-runner` 镜像启动一次性独立 `pies-updater` 容器完成预拉、停写备份、版本切换、`/api/readyz` 验收与失败自动回滚；
   - 前端顶栏管理员新版本提示跳转「系统设置 → 系统版本与更新」完成镜像源切换与一键升级闭环，并通过 Docker Playwright 真浏览器验收。

## 后续 `2.x` 演进

- **`2.2.0` 计算生态角色重定与生成器/求解器数学能力解耦**：按 `data_generator` / `generator` / `solver` / `algorithm` / `evaluator` 五类独立科研能力重定角色，在 `1.0.0` 契约基线上向后兼容新增可选 `math_model` 与 `ies.model-structure@1.0.0`，建立三层数学能力匹配门禁（格式契约 / 静态数学能力 / 生成出口与求解启动前动态实例核验），并推进官方生成器去求解器化（`ies.generator.milp`）与动态求解策略归位求解器（`ies.solver.highs`）。
- 后续 `2.x` 按[兼容与迁移政策](../developer-guide/zh-CN/compatibility-and-migration.md)以向后兼容方式持续扩展设备生态、行业评价插件与工程建模能力。
