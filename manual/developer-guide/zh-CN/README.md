# pIES 开发者指南

本指南分为两部分：**内置帮助中心**收录面向生态扩展开发者、系统集成方与运维人员的文件格式标准、公共契约、扩展与插件规范、MCP 协同及部署文档；**核心源码维护文档**（架构宪法、系统架构蓝图、14 篇后端模块手册与前端实现细则）保留于 GitHub 源码仓库供核心贡献者查阅。

## 生态扩展、格式标准与公共契约（内置帮助中心收录）

1. [文件格式标准](file-formats.md)：自包含设备原型（`.device.yaml` / `.device.zip`）、无 `device_id` 数据 CSV、财务 YAML、自包含装配 YAML、计算配置、Solver Bundle 与项目包规范。
2. [公共契约](contracts.md)：HTTP/JSON 规范、错误信封、单位与时间基准、异步任务与结果读取契约。
3. [兼容与迁移政策](compatibility-and-migration.md)：产品语义化版本、`1.0.0` 公开契约冻结基线、数据向前迁移与回滚边界及第三方制品兼容规则。
4. [扩展体系](extensions.md)：设备内容、方程能力、计算 Provider 与存储适配器的扩展机制。
5. [模型与算法](customization-center.md)：分层设备原型库、算法插件与独立公共市场 pIES Market 规范。
6. [MCP 协同适配](mcp.md)：同进程 Streamable HTTP MCP 适配边界、专用受限凭证、操作权限矩阵、文件交接与官方 Skill 规范。
7. [部署与运行](deployment.md)：Docker 容器化部署、统一配置、Worker 并发与求解隔离、健康排查及备份恢复。

## 按扩展与集成任务索引

| 任务 | 对应参考文档 |
|---|---|
| 新增设备原型或维护分层设备库目录 | [设备模型 YAML 与设备原型包](formats/device-model-yaml.md)、[模型与算法](customization-center.md) |
| 编写、校验通用设备/价格时序 CSV 或开发数据生成器插件 | [设备数据 CSV](formats/device-data-csv.md)、[价格序列 CSV](formats/price-series-csv.md)、[算法插件包](formats/algorithm-plugin-package.md) |
| 自包含装配图、设备内聚经济配置、端口网络边界与系统方程 | [装配 YAML](formats/assembly-yaml.md)、[网络边界与系统方程](formats/network-relations.md) |
| 地区通用财税规则、标准财税科目、命名金额与项目评价 | [财务 YAML](formats/finance-yaml.md)、[命名金额、支付与资产](formats/finance-relations.md) |
| 评估范围、冻结基准与维护费归口说明 | [公共契约](contracts.md#评价范围与冻结基准)、[年度维护金额来源](contracts.md#年度维护金额来源) |
| 数学问题构建、Solver Bundle 与计算配置 | [Solver Bundle](formats/solver-bundle.md)、[计算配置](formats/calculation-config.md) |
| 外部 AI 客户端 MCP 接入、专用凭证与协同知识边界 | [MCP 协同适配](mcp.md) |
| Docker 部署配置、健康检查与备份恢复 | [部署与运行](deployment.md) |

## 核心源码维护文档（仅随 GitHub 源码仓库提供）

参与 pIES 后端或前端核心源码设计与修改前，请前往 GitHub 源码仓库查阅完整开发规范：

- [架构宪法（`ARCHITECTURE_CONSTITUTION.md`）](https://github.com/ThermalEng/pIES/blob/master/manual/developer-guide/zh-CN/ARCHITECTURE_CONSTITUTION.md)：全局强制原则与冲突裁决顺序。
- [系统架构蓝图（`architecture.md`）](https://github.com/ThermalEng/pIES/blob/master/manual/developer-guide/zh-CN/architecture.md)：系统分层、端到端业务链、模块边界与依赖方向。
- [模块开发手册（`module-development.md` 与 `modules/*.md`）](https://github.com/ThermalEng/pIES/blob/master/manual/developer-guide/zh-CN/module-development.md)：后端 14 个核心模块的详细职责与边界规范。
- [领域模型与追溯链（`domain-model.md`）](https://github.com/ThermalEng/pIES/blob/master/manual/developer-guide/zh-CN/domain-model.md)、[前端与帮助中心（`frontend.md`）](https://github.com/ThermalEng/pIES/blob/master/manual/developer-guide/zh-CN/frontend.md) 与 [规范索引（`normative-index.md`）](https://github.com/ThermalEng/pIES/blob/master/manual/developer-guide/zh-CN/normative-index.md)。
